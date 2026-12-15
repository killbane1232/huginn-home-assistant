"""Asynchronous client for the Huginn Bot API."""

from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

from .const import CONF_PEER_KEY, POLL_TIMEOUT, REQUEST_TIMEOUT


class HuginnError(Exception):
    """The Bot API could not complete a request."""


class HuginnAuthError(HuginnError):
    """The API token was rejected."""


def normalize_url(value: str) -> str:
    """Validate a base URL, keeping credentials out of URLs and logs."""
    try:
        url = URL(value.strip())
        valid = (
            url.scheme in {"http", "https"}
            and url.host
            and url.port
            and url.user is None
            and not url.query_string
            and not url.fragment
        )
    except (ValueError, TypeError) as err:
        raise ValueError("Invalid Bot API URL") from err
    if not valid:
        raise ValueError("Invalid Bot API URL")
    return str(url).rstrip("/")


class HuginnClient:
    """Use Home Assistant's shared session without changing its headers."""

    def __init__(self, session: ClientSession, base_url: str, token: str) -> None:
        self._session = session
        self.base_url = normalize_url(base_url)
        self._token = token

    async def _request(
        self, method: str, path: str, *, request_timeout: int = REQUEST_TIMEOUT, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                f"{self.base_url}/api/v1/{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=ClientTimeout(total=request_timeout),
                allow_redirects=False,
                **kwargs,
            ) as response:
                if response.status in {401, 403}:
                    raise HuginnAuthError("Huginn Bot API authentication failed")
                if response.status != 200:
                    raise HuginnError(f"Huginn Bot API returned HTTP {response.status}")
                result = await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            # Do not expose response bodies, URLs, tokens or message contents.
            raise HuginnError("Cannot communicate with Huginn Bot API") from err
        if not isinstance(result, dict):
            raise HuginnError("Invalid Huginn Bot API response")
        return result

    async def get_me(self) -> dict[str, Any]:
        """Return the persistent bot identity."""
        result = await self._request("GET", "me")
        fields = ["id", "username"]
        if CONF_PEER_KEY in result:
            fields.append(CONF_PEER_KEY)
        if any(not isinstance(result.get(key), str) or not result[key] for key in fields):
            raise HuginnError("Invalid Huginn bot identity")
        return result

    async def get_update(self) -> dict[str, Any] | None:
        """Consume one event from the bot's shared, destructive event queue."""
        result = await self._request(
            "GET",
            "updates",
            params={"timeout": POLL_TIMEOUT},
            request_timeout=POLL_TIMEOUT + REQUEST_TIMEOUT,
        )
        if "event" not in result:
            raise HuginnError("Invalid Huginn update envelope")
        event = result["event"]
        if event is not None and not isinstance(event, dict):
            raise HuginnError("Invalid Huginn update event")
        return event

    async def send_message(self, chat_id: str, text: str) -> None:
        """Accept a message into core storage; this is not a delivery receipt."""
        result = await self._request("POST", "messages", json={"chat_id": chat_id, "text": text})
        if result.get("status") != "ok":
            raise HuginnError("Huginn Bot API did not accept the message")
