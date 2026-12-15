"""One notification entity per allowed Huginn chat."""

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .bot import HuginnBot, HuginnConfigEntry
from .const import CONF_LEGACY_PEER_ID, DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: HuginnConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create notifiers for the configured recipients."""
    bot = entry.runtime_data
    async_add_entities(HuginnNotify(bot, chat_id) for chat_id in bot.allowed_chat_ids)


class HuginnNotify(NotifyEntity):
    """Send text through the standard notify.send_message action."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, bot: HuginnBot, chat_id: str) -> None:
        self._bot = bot
        self._chat_id = chat_id
        # Preserve existing device and entity registry links across the RNS upgrade.
        registry_id = bot.entry.data.get(CONF_LEGACY_PEER_ID, bot.identity["id"])
        self._attr_unique_id = f"{registry_id}_{chat_id}"
        self._attr_name = chat_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, registry_id)},
            name=f"Huginn {bot.identity['username']}",
            manufacturer="Huginn",
            model="Bot API",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send a message to this chat."""
        await self._bot.async_send_message([self._chat_id], message, title)
