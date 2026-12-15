"""Test inbound authorization, event fields, retry and outgoing behavior."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.huginn_bot.api import HuginnAuthError, HuginnError
from custom_components.huginn_bot.bot import HuginnBot

from .conftest import IDENTITY


def message(**fields):
    return {
        "type": "message",
        "data": {
            "chat_id": "alice:key",
            "from": "alice",
            "text": "/ping one two",
            "msg_id": "message-id",
            **fields,
        },
    }


@pytest.fixture
def bot(hass, entry, client):
    return HuginnBot(hass, entry, client, IDENTITY, ("alice:key", "group-uuid"))


async def test_command_and_text_events(hass, bot):
    events = []
    hass.bus.async_listen("huginn_command", events.append)
    hass.bus.async_listen("huginn_text", events.append)
    bot._handle_event(message(files=[{"decryption_key": "private"}]))
    bot._handle_event(message(text="hello", msg_id="second", chat_id="group-uuid"))
    await hass.async_block_till_done()
    assert [event.event_type for event in events] == ["huginn_command", "huginn_text"]
    assert events[0].data == {
        "config_entry_id": bot.entry.entry_id,
        "chat_id": "alice:key",
        "user_id": "alice",
        "message_id": "message-id",
        "text": "/ping one two",
        "command": "/ping",
        "args": ["one", "two"],
    }
    assert "command" not in events[1].data


@pytest.mark.parametrize(
    "fields",
    [
        {"chat_id": "intruder:key"},
        {"from": "home-bot"},
        {"from": None},
        {"text": " "},
        {"text": 42},
        {"send_error": "recipient not found"},
        {"text": "/ping@another-bot"},
        {"chat_id": []},
    ],
)
async def test_ignores_unauthorized_outgoing_and_invalid(hass, bot, fields):
    with patch("homeassistant.core.EventBus.async_fire") as fire:
        bot._handle_event(message(**fields))
        bot._handle_event({"type": "peers", "data": []})
        bot._handle_event({"type": "message", "data": None})
        fire.assert_not_called()


async def test_duplicate_and_addressed_command(hass, bot):
    with patch("homeassistant.core.EventBus.async_fire") as fire:
        for _ in range(2):
            bot._handle_event(message(text="/ping@home-bot"))
        fire.assert_called_once()
        assert fire.call_args.args[1]["command"] == "/ping"


async def test_send_validates_all_targets_before_posting(bot, client):
    with pytest.raises(ServiceValidationError):
        await bot.async_send_message(["alice:key", "intruder:key"], "hello")
    client.send_message.assert_not_awaited()
    await bot.async_send_message(["alice:key", "alice:key"], "hello", "Title")
    client.send_message.assert_awaited_once_with("alice:key", "Title\n\nhello")


async def test_does_not_retry_timed_out_send(bot, client):
    client.send_message.side_effect = HuginnError("timeout")
    with pytest.raises(HomeAssistantError):
        await bot.async_send_message(["alice:key"], "hello")
    client.send_message.assert_awaited_once()


async def test_poll_reconnects_then_reauthenticates(hass, bot, client):
    client.get_update.side_effect = [HuginnError(), None, message(), HuginnAuthError()]
    with (
        patch("custom_components.huginn_bot.bot.asyncio.sleep", new_callable=AsyncMock) as sleep,
        patch("homeassistant.config_entries.ConfigEntry.async_start_reauth") as reauth,
        patch("homeassistant.core.EventBus.async_fire") as fire,
    ):
        await bot.async_poll()
        sleep.assert_awaited_once_with(1)
        reauth.assert_called_once_with(hass)
        fire.assert_called_once()


async def test_poll_cancellation(bot, client):
    client.get_update.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await bot.async_poll()


@pytest.mark.parametrize("first_result", [HuginnError(), message()])
async def test_bot_replaced_after_outage_or_during_poll(hass, bot, client, first_result):
    client.get_me.side_effect = [IDENTITY, {**IDENTITY, "id": "different"}]
    client.get_update.side_effect = [first_result, message()]
    with (
        patch("custom_components.huginn_bot.bot.asyncio.sleep", new_callable=AsyncMock),
        patch("homeassistant.config_entries.ConfigEntry.async_start_reauth") as reauth,
        patch("homeassistant.core.EventBus.async_fire") as fire,
    ):
        await bot.async_poll()
        client.get_update.assert_awaited_once()
        fire.assert_not_called()
        with pytest.raises(HomeAssistantError, match="account changed"):
            await bot.async_send_message(["alice:key"], "hello")
        client.send_message.assert_not_awaited()
        reauth.assert_called_once_with(hass)


async def test_transient_identity_check_preserves_pending_event(bot, client):
    client.get_me.side_effect = [IDENTITY, HuginnError(), IDENTITY]
    client.get_update.side_effect = [message(), asyncio.CancelledError()]
    with (
        patch("custom_components.huginn_bot.bot.asyncio.sleep", new_callable=AsyncMock) as sleep,
        patch("homeassistant.core.EventBus.async_fire") as fire,
        pytest.raises(asyncio.CancelledError),
    ):
        await bot.async_poll()
    sleep.assert_awaited_once_with(1)
    fire.assert_called_once()
