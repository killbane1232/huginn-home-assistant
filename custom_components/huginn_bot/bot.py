"""Polling and event translation for a configured Huginn bot."""

import asyncio
import logging
import re
from base64 import b64decode
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .api import HuginnAuthError, HuginnClient, HuginnError
from .const import (
    CONF_LEGACY_PEER_ID,
    CONF_PEER_KEY,
    DEDUPLICATION_SIZE,
    EVENT_COMMAND,
    EVENT_TEXT,
    MAX_BACKOFF,
)

_LOGGER = logging.getLogger(__name__)


def matches_bot(entry: ConfigEntry, identity: dict[str, Any]) -> bool:
    """Keep both the device ID and the original account key pinned when available."""
    return identity["id"] == entry.unique_id and (
        CONF_PEER_KEY not in entry.data or entry.data[CONF_PEER_KEY] == identity.get(CONF_PEER_KEY)
    )


def is_rns_upgrade(entry: ConfigEntry, identity: dict[str, Any]) -> bool:
    """Accept only a previous device UUID linked to this account by the core."""
    previous = entry.unique_id
    key = identity.get(CONF_PEER_KEY)
    if (
        not previous
        or identity.get(CONF_LEGACY_PEER_ID) != previous
        or not re.fullmatch("[0-9a-f]{32}", identity["id"])
        or identity["id"] != identity.get("peer_id")
        or not isinstance(key, str)
        or not key.startswith(identity["username"] + ":")
        or entry.data.get(CONF_PEER_KEY, key) != key
    ):
        return False
    try:
        signature = b64decode(key.removeprefix(identity["username"] + ":"), validate=True)
        return str(UUID(previous)) == previous and len(signature) == 32
    except ValueError:
        return False


@dataclass
class HuginnBot:
    """Runtime state owned by one config entry."""

    hass: HomeAssistant
    entry: ConfigEntry
    client: HuginnClient
    identity: dict[str, Any]
    allowed_chat_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._account_changed = False

    async def _check_account(self) -> bool:
        """Stop both directions until a fresh setup verifies the original bot."""
        if self._account_changed:
            return False
        current = await self.client.get_me()
        if self._account_changed:  # A concurrent send or poll detected a mismatch.
            return False
        if matches_bot(self.entry, current):
            return True
        self._account_changed = True
        _LOGGER.error("Huginn Bot API account changed. Reconfigure the original bot to resume")
        self.entry.async_start_reauth(self.hass)
        return False

    async def async_send_message(
        self, chat_ids: list[str], message: str, title: str | None = None
    ) -> None:
        """Send only to allowed chats, validating all targets before sending."""
        if not chat_ids or any(chat not in self.allowed_chat_ids for chat in chat_ids):
            raise ServiceValidationError("Choose one or more allowed Huginn chats")
        text = f"{title}\n\n{message}" if title else message
        try:
            for chat_id in dict.fromkeys(chat_ids):
                if not await self._check_account():
                    raise HomeAssistantError("Huginn account changed. Reconfigure the original bot")
                await self.client.send_message(chat_id, text)
        except HuginnAuthError:
            self.entry.async_start_reauth(self.hass)
            raise HomeAssistantError("Huginn Bot API authentication failed") from None
        except HuginnError:
            # A timed-out POST may have succeeded. Never retry it automatically.
            raise HomeAssistantError("Huginn Bot API could not send the message") from None

    def _handle_event(self, event: dict[str, Any]) -> None:
        if event.get("type") != "message" or not isinstance(event.get("data"), dict):
            return
        message = event["data"]
        chat_id, sender, text = (
            message.get("chat_id"),
            message.get("from"),
            message.get("text"),
        )
        if (
            not isinstance(chat_id, str)
            or chat_id not in self.allowed_chat_ids
            or not isinstance(sender, str)
            or not sender
            or sender == self.identity["username"]
            or message.get("send_error")
            or not isinstance(text, str)
            or not text.strip()
        ):
            return
        message_id = message.get("msg_id")
        if isinstance(message_id, str) and message_id:
            key = (chat_id, message_id)
            if key in self._seen:
                return
            self._seen[key] = None
            if len(self._seen) > DEDUPLICATION_SIZE:
                self._seen.popitem(last=False)
        data = {
            "config_entry_id": self.entry.entry_id,
            "chat_id": chat_id,
            "user_id": sender,
            "message_id": message_id if isinstance(message_id, str) else None,
            "text": text,
        }
        # Explicit fields only: files can include decryption keys and local paths.
        words = text.split()
        if words[0].startswith("/"):
            command, separator, bot_name = words[0].partition("@")
            if separator and bot_name != self.identity["username"]:
                return
            data.update(command=command, args=words[1:])
            self.hass.bus.async_fire(EVENT_COMMAND, data)
        else:
            self.hass.bus.async_fire(EVENT_TEXT, data)

    async def async_poll(self) -> None:
        """Poll until unloaded; back off on outages and request reauth on 401."""
        delay = 1
        unavailable = False
        pending = None
        while True:
            try:
                # Check before consuming another event and before dispatching the
                # previous one. Retain it if the identity check temporarily fails.
                if not await self._check_account():
                    return
                if pending is not None:
                    self._handle_event(pending)
                    pending = None
                pending = await self.client.get_update()
            except HuginnAuthError:
                self.entry.async_start_reauth(self.hass)
                return
            except HuginnError:
                if not unavailable:
                    _LOGGER.warning("Huginn Bot API is unavailable; reconnecting")
                    unavailable = True
                await asyncio.sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF)
                continue
            if unavailable:
                _LOGGER.info("Huginn Bot API connection restored")
                unavailable = False
            delay = 1


type HuginnConfigEntry = ConfigEntry[HuginnBot]
