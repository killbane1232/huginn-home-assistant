"""Connect Home Assistant to Huginn through its Bot API."""

import probatio as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import HuginnAuthError, HuginnClient, HuginnError
from .bot import HuginnBot, HuginnConfigEntry, is_rns_upgrade, matches_bot
from .const import CONF_ALLOWED_CHAT_IDS, CONF_PEER_KEY, DOMAIN, SERVICE_SEND_MESSAGE

PLATFORMS = [Platform.NOTIFY]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
SEND_MESSAGE_SCHEMA = vol.Schema(
    {
        vol.Optional("config_entry_id"): cv.string,
        vol.Optional("chat_id"): vol.All(cv.ensure_list, [cv.string], vol.Length(min=1)),
        vol.Required("message"): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional("title"): cv.string,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the action once, independently of any entry's lifecycle."""

    async def async_send_message(call: ServiceCall) -> None:
        entries = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if entry_id := call.data.get("config_entry_id"):
            entries = [entry for entry in entries if entry.entry_id == entry_id]
        if len(entries) != 1:
            raise ServiceValidationError("Select one loaded Huginn bot using config_entry_id")
        bot: HuginnBot = entries[0].runtime_data
        await bot.async_send_message(
            call.data.get("chat_id", list(bot.allowed_chat_ids)),
            call.data["message"],
            call.data.get("title"),
        )

    hass.services.async_register(
        DOMAIN, SERVICE_SEND_MESSAGE, async_send_message, schema=SEND_MESSAGE_SCHEMA
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HuginnConfigEntry) -> bool:
    """Validate credentials, add notifiers and start one cancellable poller."""
    client = HuginnClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_API_KEY]
    )
    try:
        identity = await client.get_me()
    except HuginnAuthError as err:
        raise ConfigEntryAuthFailed("Huginn Bot API authentication failed") from err
    except HuginnError as err:
        raise ConfigEntryNotReady("Cannot connect to Huginn Bot API") from err
    if is_rns_upgrade(entry, identity):
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="confirm_rns")
    if not matches_bot(entry, identity):
        raise ConfigEntryError("The endpoint now belongs to a different Huginn bot")
    # Older entries pinned only the device ID. Keep the account key once available.
    if CONF_PEER_KEY not in entry.data and (key := identity.get(CONF_PEER_KEY)):
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_PEER_KEY: key})
    entry.runtime_data = bot = HuginnBot(
        hass,
        entry,
        client,
        identity,
        tuple(entry.options.get(CONF_ALLOWED_CHAT_IDS, entry.data[CONF_ALLOWED_CHAT_IDS])),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(hass, bot.async_poll(), "Huginn Bot polling")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HuginnConfigEntry) -> bool:
    """Unload entities; Home Assistant cancels entry-owned background tasks."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
