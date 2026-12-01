"""Exercise the actual HTTP client against an in-process aiohttp server."""

import asyncio

import pytest
from aiohttp import ClientSession, web

from custom_components.huginn_bot.api import (
    HuginnAuthError,
    HuginnClient,
    HuginnError,
    normalize_url,
)

pytestmark = pytest.mark.usefixtures("socket_enabled")


async def test_contract(aiohttp_server):
    calls = []

    async def handler(request):
        assert request.headers["Authorization"] == "Bearer secret"
        calls.append((request.method, request.path))
        if request.path.endswith("/me"):
            return web.json_response({"id": "bot", "username": "home"})
        if request.path.endswith("/updates"):
            assert request.query["timeout"] == "25"
            return web.json_response({"event": {"type": "message", "data": {"text": "/ping"}}})
        assert await request.json() == {"chat_id": "alice:key", "text": "hello"}
        return web.json_response({"status": "ok"})

    app = web.Application()
    app.router.add_route("*", "/prefix/api/v1/{method}", handler)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = HuginnClient(session, str(server.make_url("/prefix/")), "secret")
        assert (await client.get_me())["id"] == "bot"
        assert (await client.get_update())["data"]["text"] == "/ping"
        await client.send_message("alice:key", "hello")
        assert "Authorization" not in session.headers
    assert len(calls) == 3


@pytest.mark.parametrize("status", [301, 401, 403, 429, 500])
async def test_http_errors_and_no_redirects(aiohttp_server, status):
    async def handler(request):
        return web.Response(status=status, headers={"Location": "/must-not-follow"}, text="secret")

    app = web.Application()
    app.router.add_get("/api/v1/me", handler)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = HuginnClient(session, str(server.make_url("/")), "secret")
        error = HuginnAuthError if status in {401, 403} else HuginnError
        with pytest.raises(error) as raised:
            await client.get_me()
        assert "secret" not in str(raised.value)
        assert "must-not-follow" not in str(raised.value)


@pytest.mark.parametrize("payload", [{}, [], {"event": []}, {"event": "bad"}])
async def test_rejects_malformed_updates(aiohttp_server, payload):
    async def handler(request):
        return web.json_response(payload)

    app = web.Application()
    app.router.add_get("/api/v1/updates", handler)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = HuginnClient(session, str(server.make_url("/")), "secret")
        with pytest.raises(HuginnError):
            await client.get_update()


async def test_empty_update_and_cancellation(aiohttp_server):
    pending = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return web.json_response({"event": None})
        pending.set()
        await release.wait()
        return web.json_response({"event": None})

    app = web.Application()
    app.router.add_get("/api/v1/updates", handler)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = HuginnClient(session, str(server.make_url("/")), "secret")
        assert await client.get_update() is None
        task = asyncio.create_task(client.get_update())
        await pending.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://host",
        "http://user:pass@host",
        "http://host?token=x",
        "http://host/#x",
        "host",
        "http://host:bad",
    ],
)
def test_invalid_urls(url):
    with pytest.raises(ValueError):
        normalize_url(url)
