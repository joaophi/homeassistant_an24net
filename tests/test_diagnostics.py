"""Diagnostics tests."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from .conftest import PIN, FakeClient


async def test_diagnostics(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    data = await get_diagnostics_for_config_entry(hass, hass_client, setup_integration)
    assert set(data) == {"status", "messages", "rf_failure_zones", "events"}
    assert data["messages"]["name"] == "ANM 24 NET"
    assert data["status"]["version"] == "1.0.3"
    # The PIN never ends up in diagnostics
    assert PIN not in str(data)
