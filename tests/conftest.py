"""Fixtures for the Alarme Intelbras tests.

The panel is replaced by FakeClient, patched in where the integration creates
ClientAMT (setup and config flow), so no test opens a socket.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PIN, CONF_PORT
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.intelbras.config_flow import CONF_REQUIRE_CODE
from custom_components.intelbras.const import DOMAIN
from custom_components.intelbras.protocol import (
    SYNC_NAME,
    EventRecord,
    Status,
    ZoneStatus,
)

MAC = "aa:bb:cc:dd:ee:ff"
PIN = "1234"
ENTRY_DATA = {CONF_HOST: "192.168.1.2", CONF_PORT: 9009, CONF_MAC: MAC, CONF_PIN: PIN}
# Zones 1, 2 and 3 (indexes 0-2) are enabled
ENABLED_ZONES = (0, 1, 2)
ZONE_NAMES = ["Sala", "Cozinha", "Garagem", *([""] * 21)]


def make_zone(index: int, **changes: bool) -> ZoneStatus:
    zone: ZoneStatus = {
        "open": False,
        "violated": False,
        "annulled": False,
        "stay": False,
        "enabled": index in ENABLED_ZONES,
        "low_battery": False,
    }
    zone.update(changes)  # type: ignore[typeddict-item]
    return zone


def make_status(**changes: Any) -> Status:
    status: Status = {
        "version": "1.0.3",
        "partitionedPanel": False,
        "partitionAArmed": False,
        "partitionBArmed": False,
        "sirenTriggered": False,
        "battery": {
            "envoltorio": True,
            "primeiroNivel": True,
            "segundoNivel": True,
            "terceiroNivel": True,
            "envoltorioPisc": False,
        },
        "zones": [make_zone(i) for i in range(24)],
        "pgm": False,
        "no_energy": False,
        "upstream_push": True,
    }
    status.update(changes)  # type: ignore[typeddict-item]
    return status


def push_bytes(qualifier: int, code: int, zone: int = 0) -> bytes:
    """A PUSH (0xB4) payload in the panel's Contact ID layout (0 is sent as 0x0A)."""

    def digits(value: int) -> list[int]:
        return [int(d) or 0x0A for d in f"{value:03d}"]

    data = bytearray(28)
    data[7] = qualifier
    data[8:11] = bytes(digits(code))
    data[13:16] = bytes(digits(zone))
    data[16:22] = bytes([11, 12, 26, 15, 30, 0])
    return bytes(data)


def event(qualifier: int, code: int, zone: int = 0, index: int = 0) -> EventRecord:
    return {
        "timestamp": "2026-12-11 15:30:00",
        "qualifier": qualifier,
        "code": code,
        "zone": zone,
        "ring_index": index,
    }


class FakeClient:
    """Stands in for ClientAMT: every call answers from in-memory state."""

    def __init__(self, host: str, port: int, mac: str, pin: str) -> None:
        self.host = host
        self.port = port
        self.mac = bytes.fromhex(mac.replace(":", ""))
        self.pin = pin
        self.is_proxy = True
        self.on_push: Any = None
        self.status_data = make_status()
        self.events: list[EventRecord] = []
        self.status = AsyncMock(side_effect=lambda: self.status_data)
        self.sync = AsyncMock(side_effect=self._sync)
        self.fetch_events = AsyncMock(side_effect=lambda: self.events)
        self.arm = AsyncMock()
        self.disarm = AsyncMock()
        self.panic = AsyncMock()
        self.pgm = AsyncMock()
        self.bypass = AsyncMock()
        self.set_upstream_push = AsyncMock()

    async def run(self) -> None:
        await asyncio.Event().wait()  # the real one loops until cancelled

    async def _sync(self, type: int, indexes: bytes = b"\x00") -> list[str]:
        if type == SYNC_NAME:
            return ["ANM 24 NET"]
        return [ZONE_NAMES[i] for i in indexes]


@pytest.fixture
def client() -> Generator[FakeClient]:
    """The fake panel; the same instance is used by setup and config flows."""
    fake = FakeClient(*ENTRY_DATA.values())  # type: ignore[arg-type]

    def factory(host: str, port: int, mac: str, pin: str) -> FakeClient:
        fake.host, fake.port, fake.pin = host, port, pin
        return fake

    with (
        patch("custom_components.intelbras.ClientAMT", side_effect=factory),
        patch("custom_components.intelbras.config_flow.ClientAMT", side_effect=factory),
    ):
        yield fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="ANM 24 NET",
        unique_id=MAC,
        data=ENTRY_DATA,
        options={CONF_REQUIRE_CODE: True},
    )


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the integration with the fake panel."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


def entity_id(hass: HomeAssistant, domain: str, key: str = "") -> str:
    """Entity ID from the unique_id suffix after the MAC, e.g. "_zone_01_open"."""
    from homeassistant.helpers import entity_registry as er

    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{MAC}{key}")
    assert found is not None, f"no {domain} entity with unique_id {MAC}{key}"
    return found


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Poll the panel now instead of waiting 5 s."""
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
