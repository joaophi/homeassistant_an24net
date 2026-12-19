"""Coordinator tests: polling, push events, repair issues and failures."""

from __future__ import annotations

import logging
from time import monotonic as real_monotonic
from unittest.mock import patch

import pytest
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.components.binary_sensor import DOMAIN as BS_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry

from custom_components.intelbras.const import DOMAIN
from custom_components.intelbras.protocol import (
    PanelBusyError,
    PanelNotConnectedError,
    WrongPasswordError,
)

from .conftest import (
    MAC,
    FakeClient,
    entity_id,
    event,
    make_status,
    make_zone,
    push_bytes,
    refresh,
)

MONOTONIC = "custom_components.intelbras.coordinator.monotonic"


def issue_ids(hass: HomeAssistant) -> set[str]:
    return {
        issue_id for (domain, issue_id) in ir.async_get(hass).issues if domain == DOMAIN
    }


async def push(hass: HomeAssistant, client: FakeClient, *args: int) -> None:
    client.on_push(push_bytes(*args))
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("events", "state"),
    [
        ([(3, 401)], AlarmControlPanelState.ARMED_AWAY),
        ([(3, 456)], AlarmControlPanelState.ARMED_HOME),
        ([(3, 401), (1, 401)], AlarmControlPanelState.DISARMED),
        ([(1, 130, 1)], AlarmControlPanelState.TRIGGERED),
    ],
)
async def test_push_alarm_state(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    events: list[tuple[int, ...]],
    state: AlarmControlPanelState,
) -> None:
    for args in events:
        await push(hass, client, *args)
    assert hass.states.get(entity_id(hass, ALARM_DOMAIN)).state == state


async def test_push_updates_entities(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    energy = entity_id(hass, BS_DOMAIN, "_energy")
    violated = entity_id(hass, BS_DOMAIN, "_zone_01_violated")
    battery = entity_id(hass, BS_DOMAIN, "_zone_02_low_battery")
    pgm = entity_id(hass, SWITCH_DOMAIN, "_pgm")

    for args, eid, state in [
        ((1, 301), energy, STATE_OFF),
        ((3, 301), energy, STATE_ON),
        ((1, 130, 1), violated, STATE_ON),
        ((3, 130, 1), violated, STATE_OFF),
        ((1, 384, 2), battery, STATE_ON),
        ((3, 384, 2), battery, STATE_OFF),
        ((1, 422), pgm, STATE_ON),
        ((3, 422), pgm, STATE_OFF),
    ]:
        await push(hass, client, *args)
        assert hass.states.get(eid).state == state, args


async def test_push_ignored(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown events change nothing; garbage is logged, not raised."""
    await push(hass, client, 1, 999)
    await push(hass, client, 1, 130, 30)  # burglary on a zone that doesn't exist
    assert hass.states.get(entity_id(hass, ALARM_DOMAIN)).state == (
        AlarmControlPanelState.DISARMED
    )
    client.on_push(b"\x01")
    assert "Failed to parse push event: 01" in caplog.text


async def test_burglary_issue(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    await push(hass, client, 1, 130, 1)
    await push(hass, client, 1, 130, 2)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "burglary_1")
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {"zone": "Sala"}

    await push(hass, client, 3, 130, 1)  # restore
    assert issue_ids(hass) == {"burglary_2"}
    await push(hass, client, 1, 401)  # disarm clears them all
    assert issue_ids(hass) == set()


async def test_rf_and_system_battery_issues(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    await push(hass, client, 1, 147, 3)
    await push(hass, client, 1, 302)
    assert issue_ids(hass) == {"rf_supervision_failure_3", "system_battery_low"}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "rf_supervision_failure_3")
    assert issue.translation_placeholders == {"zone": "Garagem"}

    await push(hass, client, 3, 147, 3)
    await push(hass, client, 3, 302)
    assert issue_ids(hass) == set()


async def test_issues_restored_from_event_log(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    """At setup, the newest event per zone in the panel's log decides."""
    client.events = [  # newest first
        event(1, 147, zone=1),
        event(3, 147, zone=2),
        event(1, 147, zone=2),
        event(1, 147, zone=9),  # disabled zone: ignored
        event(1, 302),
        event(3, 302),
    ]
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_ids(hass) == {"rf_supervision_failure_1", "system_battery_low"}
    assert (
        hass.states.get(entity_id(hass, BS_DOMAIN, "_zone_01_open")).state
        == STATE_UNAVAILABLE
    )


async def test_low_battery_issues(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    """Low battery issues follow the live status bitmask."""
    client.status_data = make_status(
        zones=[make_zone(i, low_battery=i == 0) for i in range(24)]
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_ids(hass) == {"low_battery_1"}

    client.status_data = make_status(
        zones=[make_zone(i, low_battery=i == 1) for i in range(24)]
    )
    await refresh(hass, config_entry)
    assert issue_ids(hass) == {"low_battery_2"}


async def test_unavailable_and_recovery(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After a failed poll, the next good one re-reads names and the event log."""
    eid = entity_id(hass, ALARM_DOMAIN)
    client.status.side_effect = PanelBusyError("Outro dispositivo conectado")
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == STATE_UNAVAILABLE
    assert "Outro dispositivo conectado" in caplog.text

    client.status.side_effect = lambda: client.status_data
    client.sync.reset_mock()
    client.fetch_events.reset_mock()
    with caplog.at_level(logging.INFO):
        await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == AlarmControlPanelState.DISARMED
    assert client.sync.await_count == 4  # name + 3 batches of zone names
    client.fetch_events.assert_awaited_once()
    assert "Connection recovered" in caplog.text


async def test_names_resynced_every_30_minutes(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    client.sync.reset_mock()
    await refresh(hass, setup_integration)
    client.sync.assert_not_awaited()

    with patch("custom_components.intelbras.coordinator.monotonic", return_value=10**9):
        await refresh(hass, setup_integration)
    assert client.sync.await_count == 4


async def test_sync_failures_are_not_fatal(
    hass: HomeAssistant,
    client: FakeClient,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Names and the event log are best effort: setup still succeeds."""
    client.sync.side_effect = TimeoutError()
    client.fetch_events.side_effect = TimeoutError()
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert "using defaults" in caplog.text
    assert "Failed to fetch event log" in caplog.text
    # Default names
    assert entity_id(hass, BS_DOMAIN, "_zone_01_open") == "binary_sensor.zone_01"


async def test_failed_names_retried_after_a_minute(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    """A failed name read is retried in 60 s, not 30 min (nor host uptime)."""
    client.sync.side_effect = PanelNotConnectedError("Central não conectada")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    client.sync.side_effect = client._sync  # pyright: ignore[reportPrivateUsage]
    client.sync.reset_mock()

    now = real_monotonic()
    with patch(MONOTONIC, return_value=now + 50):
        await refresh(hass, config_entry)
    client.sync.assert_not_awaited()

    with patch(MONOTONIC, return_value=now + 61):
        await refresh(hass, config_entry)
    assert client.sync.await_count == 4


async def test_late_names_rename_devices(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    """Names read after setup rename the existing devices, keeping user names."""
    client.sync.side_effect = PanelNotConnectedError("Central não conectada")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = dr.async_get(hass)

    def device(identifier: str) -> dr.DeviceEntry:
        found = registry.async_get_device_by_identifier(
            (DOMAIN, identifier), config_entry.entry_id
        )
        assert found is not None
        return found

    assert device(MAC).name == "AN24Net"
    assert device(f"{MAC}_zone_01").name == "Zone 01"
    registry.async_update_device(device(f"{MAC}_zone_02").id, name_by_user="Minha")
    zone1 = entity_id(hass, BS_DOMAIN, "_zone_01_open")
    assert hass.states.get(zone1).attributes["friendly_name"] == "Zone 01"

    client.sync.side_effect = client._sync  # pyright: ignore[reportPrivateUsage]
    with patch(MONOTONIC, return_value=real_monotonic() + 61):
        await refresh(hass, config_entry)

    assert device(MAC).name == "ANM 24 NET"
    assert device(f"{MAC}_zone_01").name == "Sala"
    assert device(f"{MAC}_zone_02").name == "Cozinha"
    assert device(f"{MAC}_zone_02").name_by_user == "Minha"
    assert device(f"{MAC}_zone_03").name == "Garagem"
    assert hass.states.get(zone1).attributes["friendly_name"] == "Sala"


async def test_setup_retries_when_panel_unreachable(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    client.status.side_effect = TimeoutError()
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_wrong_pin_starts_reauth(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    client.status.side_effect = WrongPasswordError()
    await refresh(hass, setup_integration)
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
