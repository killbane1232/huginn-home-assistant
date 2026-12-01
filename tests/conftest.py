"""Fixtures using real Home Assistant with a mocked external Bot API."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.huginn_bot.const import DOMAIN

IDENTITY = {"id": "bot-id", "username": "home-bot", "peer_id": "bot-id"}
CONFIG = {
    "url": "http://bot-api:8081",
    "api_key": "test-secret",
    "allowed_chat_ids": ["alice:key", "group-uuid"],
}


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    """Enable discovery of custom_components from this project."""
    yield


@pytest.fixture
def entry(hass):
    result = MockConfigEntry(domain=DOMAIN, unique_id="bot-id", title="Huginn", data=CONFIG)
    result.add_to_hass(hass)
    return result


@pytest.fixture
def client():
    async def wait_for_event():
        await asyncio.Event().wait()

    with patch("custom_components.huginn_bot.api.HuginnClient", autospec=True) as factory:
        mock = factory.return_value
        mock.get_me = AsyncMock(return_value=IDENTITY)
        mock.get_update = AsyncMock(side_effect=wait_for_event)
        mock.send_message = AsyncMock()
        with (
            patch("custom_components.huginn_bot.HuginnClient", return_value=mock),
            patch("custom_components.huginn_bot.config_flow.HuginnClient", return_value=mock),
        ):
            yield mock
