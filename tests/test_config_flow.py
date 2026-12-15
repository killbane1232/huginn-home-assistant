"""Exercise the Home Assistant flow manager with real config schemas."""

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.huginn_bot.api import HuginnAuthError, HuginnError
from custom_components.huginn_bot.const import DOMAIN

from .conftest import CONFIG, IDENTITY


@pytest.mark.parametrize("account", [{}, {"peer_key": "home-bot:first"}])
async def test_user_flow(hass, client, account):
    client.get_me.return_value = {**IDENTITY, **account}
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    with patch("custom_components.huginn_bot.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**CONFIG, "url": "http://bot-api:8081/"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**CONFIG, **account}
    assert result["result"].unique_id == IDENTITY["id"]


@pytest.mark.parametrize(
    "error,expected",
    [
        (HuginnAuthError(), "invalid_auth"),
        (HuginnError(), "cannot_connect"),
    ],
)
async def test_connection_errors(hass, client, error, expected):
    client.get_me.side_effect = error
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data=CONFIG
    )
    assert result["errors"] == {"base": expected}


@pytest.mark.parametrize(
    "changes", [{"url": "bad"}, {"allowed_chat_ids": []}, {"allowed_chat_ids": [" "]}]
)
async def test_invalid_configuration(hass, client, changes):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data={**CONFIG, **changes}
    )
    assert result["errors"] == {"base": "invalid_config"}
    client.get_me.assert_not_awaited()


async def test_duplicate_bot(hass, client, entry):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data=CONFIG
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"allowed_chat_ids": ["bob:key", " bob:key "]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["allowed_chat_ids"] == ["bob:key"]


async def test_reauth(hass, entry, client):
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=entry.data,
    )
    assert result["step_id"] == "reauth_confirm"
    assert "test-secret" not in str(result["data_schema"])
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": CONFIG["url"], "api_key": "new-secret"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["api_key"] == "new-secret"
    assert entry.data["allowed_chat_ids"] == CONFIG["allowed_chat_ids"]


async def test_reconfigure_rejects_different_bot(hass, entry, client):
    client.get_me.return_value = {**IDENTITY, "id": "another-bot"}
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        data={"url": "http://another-host", "api_key": "new-secret"},
    )
    assert result["reason"] == "wrong_account"
    assert entry.data == CONFIG
