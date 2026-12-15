"""Preserve automation references only after an explicit same-account RNS upgrade."""

from base64 import b64encode

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.huginn_bot.api import HuginnAuthError, HuginnError
from custom_components.huginn_bot.const import DOMAIN

from .conftest import CONFIG, IDENTITY

OLD_ID = "00000000-0000-4000-8000-000000000001"
RNS_ID = "ab" * 16
NEW_KEY = "home-bot:" + b64encode(bytes(range(32))).decode()
RNS = {**IDENTITY, "id": RNS_ID, "peer_id": RNS_ID, "peer_key": NEW_KEY, "legacy_peer_id": OLD_ID}
CREDENTIALS = {"url": CONFIG["url"], "api_key": "new-secret"}


@pytest.fixture
def previous(hass, client):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OLD_ID,
        data=CONFIG,
        options={"allowed_chat_ids": ["alice:key"]},
    )
    entry.add_to_hass(hass)
    client.get_me.return_value = RNS
    return entry


async def reconfigure(hass, previous):
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": previous.entry_id},
        data=CREDENTIALS,
    )


async def test_upgrade_preserves_registry_and_options(hass, client, previous):
    client.get_me.return_value = {**IDENTITY, "id": OLD_ID, "peer_id": OLD_ID}
    assert await hass.config_entries.async_setup(previous.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    (before,) = er.async_entries_for_config_entry(registry, previous.entry_id)
    assert before.device_id and before.unique_id == f"{OLD_ID}_alice:key"
    assert await hass.config_entries.async_unload(previous.entry_id)

    client.get_me.return_value = RNS
    assert not await hass.config_entries.async_setup(previous.entry_id)
    assert previous.state is config_entries.ConfigEntryState.SETUP_ERROR
    result = await reconfigure(hass, previous)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_rns"
    assert result["description_placeholders"] == {"previous": OLD_ID, "current": RNS_ID}
    assert "new-secret" not in str(result)
    assert previous.unique_id == OLD_ID
    assert previous.data == CONFIG

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert previous.state is config_entries.ConfigEntryState.LOADED
    assert previous.unique_id == RNS_ID
    assert previous.data["api_key"] == "new-secret"
    assert previous.runtime_data.allowed_chat_ids == ("alice:key",)
    (after,) = er.async_entries_for_config_entry(registry, previous.entry_id)
    assert (after.entity_id, after.device_id, after.unique_id) == (
        before.entity_id,
        before.device_id,
        before.unique_id,
    )
    assert await hass.config_entries.async_unload(previous.entry_id)

    client.get_me.return_value = {**RNS, "peer_key": "home-bot:" + b64encode(bytes(32)).decode()}
    assert not await hass.config_entries.async_setup(previous.entry_id)
    assert (await reconfigure(hass, previous))["reason"] == "wrong_account"


@pytest.mark.parametrize(
    "change",
    [
        {"legacy_peer_id": None},
        {"legacy_peer_id": "00000000-0000-4000-8000-000000000002"},
        {"peer_key": None},
        {"peer_key": "home-bot:bad"},
        {"peer_key": NEW_KEY.replace("home-bot", "other")},
        {"id": "ef" * 16},
        {"id": "other", "peer_id": "other"},
    ],
)
async def test_reject_unverified_upgrade(hass, previous, client, change):
    client.get_me.return_value = {**RNS, **change}
    assert (await reconfigure(hass, previous))["reason"] == "wrong_account"
    assert previous.data == CONFIG
    assert previous.unique_id == OLD_ID


async def test_recheck_at_confirmation(hass, previous, client):
    result = await reconfigure(hass, previous)
    client.get_me.return_value = {**RNS, "peer_key": "home-bot:" + b64encode(bytes(32)).decode()}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["reason"] == "wrong_account"
    assert previous.data == CONFIG
    assert previous.unique_id == OLD_ID


@pytest.mark.parametrize(
    "error,step,reason",
    [
        (HuginnAuthError(), "reconfigure", "invalid_auth"),
        (HuginnError(), "confirm_rns", "cannot_connect"),
    ],
)
async def test_failed_confirmation_can_be_cancelled(hass, previous, client, error, step, reason):
    result = await reconfigure(hass, previous)
    client.get_me.side_effect = error
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == step
    assert result["errors"] == {"base": reason}
    assert "new-secret" not in str(result)
    hass.config_entries.flow.async_abort(result["flow_id"])
    assert previous.unique_id == OLD_ID
    assert previous.data == CONFIG


async def test_duplicate_destination(hass, previous):
    MockConfigEntry(domain=DOMAIN, unique_id=RNS_ID, data=CONFIG).add_to_hass(hass)
    assert (await reconfigure(hass, previous))["reason"] == "already_configured"
    assert previous.unique_id == OLD_ID


async def test_other_flows_require_reconfigure(hass, previous):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data=CONFIG
    )
    assert result["reason"] == "reconfigure_rns"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_REAUTH, "entry_id": previous.entry_id},
        data=previous.data,
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["reason"] == "reconfigure_rns"
    assert previous.unique_id == OLD_ID
    assert previous.data == CONFIG
