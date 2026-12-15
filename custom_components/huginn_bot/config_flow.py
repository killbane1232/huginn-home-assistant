"""UI configuration, reconfiguration, reauthentication and chat allowlist."""

from typing import Any

import probatio as vol
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import HuginnAuthError, HuginnClient, HuginnError, normalize_url
from .bot import HuginnConfigEntry, is_rns_upgrade, matches_bot
from .const import CONF_ALLOWED_CHAT_IDS, CONF_LEGACY_PEER_ID, CONF_PEER_KEY, DOMAIN


def chat_ids(value: Any) -> list[str]:
    """Normalize and deduplicate a nonempty allowlist."""
    if not isinstance(value, list) or not value:
        raise ValueError("At least one chat is required")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError("Invalid chat ID")
    return list(dict.fromkeys(item.strip() for item in value))


def chats_schema(default: list[str] | None = None) -> vol.Schema:
    """Allow adding individual string chat identifiers in the UI."""
    return vol.Schema(
        {
            vol.Required(CONF_ALLOWED_CHAT_IDS, default=default or []): selector.TextSelector(
                selector.TextSelectorConfig(multiple=True)
            )
        }
    )


def connection_schema(default: dict[str, Any]) -> vol.Schema:
    """Do not send the stored token back to the browser."""
    return vol.Schema(
        {
            vol.Required(CONF_URL, default=default.get(CONF_URL, "")): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
            ),
            vol.Required(CONF_API_KEY): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
        }
    )


class HuginnConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure a Huginn bot by its persistent core ID."""

    VERSION = 1
    _upgrade: dict[str, str]

    async def _connection_step(
        self, step_id: str, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        entry = None
        if step_id == "reauth_confirm":
            entry = self._get_reauth_entry()
        elif step_id == "reconfigure":
            entry = self._get_reconfigure_entry()
        defaults = dict(entry.data) if entry else {}
        errors: dict[str, str] = {}
        if user_input is not None:
            defaults.update(user_input)
            try:
                data = {
                    CONF_URL: normalize_url(user_input[CONF_URL]),
                    CONF_API_KEY: user_input[CONF_API_KEY].strip(),
                }
                if not data[CONF_API_KEY]:
                    raise HuginnAuthError("Empty token")
                if entry is None:
                    data[CONF_ALLOWED_CHAT_IDS] = chat_ids(user_input[CONF_ALLOWED_CHAT_IDS])
                client = HuginnClient(
                    async_get_clientsession(self.hass), data[CONF_URL], data[CONF_API_KEY]
                )
                identity = await client.get_me()
                if key := identity.get(CONF_PEER_KEY):
                    data[CONF_PEER_KEY] = key
            except ValueError:
                errors["base"] = "invalid_config"
            except HuginnAuthError:
                errors["base"] = "invalid_auth"
            except HuginnError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(identity["id"])
                if entry is not None:
                    if is_rns_upgrade(entry, identity):
                        if step_id != "reconfigure":
                            return self.async_abort(reason="reconfigure_rns")
                        self._abort_if_unique_id_configured()
                        self._upgrade = {
                            **data,
                            CONF_LEGACY_PEER_ID: entry.unique_id,
                            CONF_PEER_KEY: identity[CONF_PEER_KEY],
                        }
                        return await self.async_step_confirm_rns()
                    if not matches_bot(entry, identity):
                        return self.async_abort(reason="wrong_account")
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates=data,
                        reason="reauth_successful"
                        if step_id == "reauth_confirm"
                        else "reconfigure_successful",
                    )
                self._abort_if_unique_id_configured()
                if any(is_rns_upgrade(old, identity) for old in self._async_current_entries()):
                    return self.async_abort(reason="reconfigure_rns")
                return self.async_create_entry(title=f"Huginn {identity['username']}", data=data)
        schema = connection_schema(defaults)
        if entry is None:
            schema = schema.extend(chats_schema(defaults.get(CONF_ALLOWED_CHAT_IDS)).schema)
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Add a bot."""
        return await self._connection_step("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Change the address or token, preserving the bot identity."""
        return await self._connection_step("reconfigure", user_input)

    async def async_step_confirm_rns(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Only change the device address after explicit confirmation and a fresh check."""
        entry = self._get_reconfigure_entry()
        data = self._upgrade
        errors: dict[str, str] = {}
        if user_input is not None:
            client = HuginnClient(
                async_get_clientsession(self.hass), data[CONF_URL], data[CONF_API_KEY]
            )
            try:
                identity = await client.get_me()
            except HuginnAuthError:
                return self.async_show_form(
                    step_id="reconfigure",
                    data_schema=connection_schema(data),
                    errors={"base": "invalid_auth"},
                )
            except HuginnError:
                errors["base"] = "cannot_connect"
            else:
                if (
                    not is_rns_upgrade(entry, identity)
                    or entry.unique_id != data[CONF_LEGACY_PEER_ID]
                    or identity["id"] != self.unique_id
                    or identity[CONF_PEER_KEY] != data[CONF_PEER_KEY]
                ):
                    return self.async_abort(reason="wrong_account")
                self._abort_if_unique_id_configured()
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=self.unique_id,
                    data_updates=data,
                    reason="reconfigure_successful",
                )
        return self.async_show_form(
            step_id="confirm_rns",
            data_schema=vol.Schema({}),
            description_placeholders={
                "previous": data[CONF_LEGACY_PEER_ID],
                "current": self.unique_id,
            },
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Request a new token when the current one is rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Validate replacement credentials."""
        return await self._connection_step("reauth_confirm", user_input)

    @staticmethod
    @callback
    def async_get_options_flow(entry: HuginnConfigEntry) -> HuginnOptionsFlow:
        """Create the allowlist editor."""
        return HuginnOptionsFlow()


class HuginnOptionsFlow(config_entries.OptionsFlowWithReload):
    """Reload notifiers and polling after updating allowed chats."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors = {}
        current = self.config_entry.options.get(
            CONF_ALLOWED_CHAT_IDS, self.config_entry.data[CONF_ALLOWED_CHAT_IDS]
        )
        if user_input is not None:
            try:
                allowed = chat_ids(user_input[CONF_ALLOWED_CHAT_IDS])
            except ValueError:
                errors["base"] = "invalid_chats"
            else:
                return self.async_create_entry(title="", data={CONF_ALLOWED_CHAT_IDS: allowed})
        return self.async_show_form(
            step_id="init", data_schema=chats_schema(current), errors=errors
        )
