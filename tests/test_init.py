"""Check real HA setup, notifiers, service routing and task cleanup."""

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.huginn_bot.api import HuginnAuthError, HuginnError
from custom_components.huginn_bot.const import DOMAIN

from .conftest import CONFIG, IDENTITY


async def test_changed_account_key_blocks_sends_until_reauth(hass, entry, client):
    original = {**IDENTITY, "peer_key": "home-bot:first"}
    client.get_me.return_value = original
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data["peer_key"] == original["peer_key"]
    client.get_me.return_value = {**IDENTITY, "peer_key": "home-bot:second"}
    with pytest.raises(HomeAssistantError, match="account changed"):
        await entry.runtime_data.async_send_message(["alice:key"], "hello")
    await hass.async_block_till_done()
    client.send_message.assert_not_awaited()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["step_id"] == "reauth_confirm"
    client.get_me.return_value = original
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"url": CONFIG["url"], "api_key": CONFIG["api_key"]}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    await entry.runtime_data.async_send_message(["alice:key"], "hello")
    client.send_message.assert_awaited_once_with("alice:key", "hello")
    await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_notify_send_and_unload(hass, entry, client):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    notifiers = hass.states.async_all("notify")
    assert len(notifiers) == 2
    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": notifiers[0].entity_id, "message": "hello", "title": "Home"},
        blocking=True,
    )
    client.send_message.assert_awaited_once_with("alice:key", "Home\n\nhello")
    assert entry._background_tasks
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not entry._background_tasks
    assert all(state.state == "unavailable" for state in hass.states.async_all("notify"))


async def test_send_action_default_targets_and_allowlist(hass, entry, client):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "send_message", {"message": "hello"}, blocking=True)
    assert client.send_message.await_count == 2
    client.send_message.reset_mock()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "send_message",
            {"chat_id": ["alice:key", "bad"], "message": "hello"},
            blocking=True,
        )
    client.send_message.assert_not_awaited()
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "send_message", {"message": "hello"}, blocking=True)


async def test_multiple_bots_require_explicit_selection(hass, entry, client):
    assert await hass.config_entries.async_setup(entry.entry_id)
    second = MockConfigEntry(domain=DOMAIN, unique_id="second-bot", data=CONFIG)
    second.add_to_hass(hass)
    client.get_me.return_value = {**IDENTITY, "id": "second-bot"}
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "send_message", {"message": "hello"}, blocking=True)
    await hass.services.async_call(
        DOMAIN,
        "send_message",
        {"message": "hello", "config_entry_id": second.entry_id, "chat_id": "alice:key"},
        blocking=True,
    )
    client.send_message.assert_awaited_once_with("alice:key", "hello")
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.config_entries.async_unload(second.entry_id)


@pytest.mark.parametrize(
    "error,state",
    [
        (HuginnAuthError(), ConfigEntryState.SETUP_ERROR),
        (HuginnError(), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_errors(hass, entry, client, error, state):
    client.get_me.side_effect = error
    with patch("homeassistant.config_entries.ConfigEntry.async_start_reauth"):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is state
    client.get_update.assert_not_awaited()


async def test_options_reload_replaces_poller_and_notifiers(hass, entry, client):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    old_tasks = set(entry._background_tasks)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"allowed_chat_ids": ["bob:key"]}
    )
    await hass.async_block_till_done()
    assert all(task.cancelled() for task in old_tasks)
    assert entry.runtime_data.allowed_chat_ids == ("bob:key",)
    assert len(entry._background_tasks) == 1
    await hass.services.async_call(DOMAIN, "send_message", {"message": "hi"}, blocking=True)
    client.send_message.assert_awaited_once_with("bob:key", "hi")
    await hass.config_entries.async_unload(entry.entry_id)
