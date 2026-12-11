"""Binary sensor tests."""

from __future__ import annotations

from homeassistant.components.binary_sensor import DOMAIN as BS_DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from .conftest import FakeClient, entity_id, make_status, make_zone, push_bytes, refresh


async def test_zone_sensors(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    for prop in ("open", "violated", "stay", "low_battery"):
        assert (
            hass.states.get(entity_id(hass, BS_DOMAIN, f"_zone_01_{prop}")).state
            == STATE_OFF
        )
    # The open sensor takes the zone's name
    assert entity_id(hass, BS_DOMAIN, "_zone_01_open") == "binary_sensor.sala"

    zones = [make_zone(i, open=i == 0, low_battery=i == 1) for i in range(24)]
    client.status_data = make_status(zones=zones)
    await refresh(hass, setup_integration)
    assert hass.states.get("binary_sensor.sala").state == STATE_ON
    assert (
        hass.states.get(entity_id(hass, BS_DOMAIN, "_zone_02_low_battery")).state
        == STATE_ON
    )


async def test_energy(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    eid = entity_id(hass, BS_DOMAIN, "_energy")
    assert hass.states.get(eid).state == STATE_ON

    client.status_data = make_status(no_energy=True)
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == STATE_OFF


async def test_zones_added_and_removed(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    """Enabling a zone adds its entities; disabling makes them unavailable."""
    registry = er.async_get(hass)
    unique_id = "aa:bb:cc:dd:ee:ff_zone_05_open"
    assert registry.async_get_entity_id(BS_DOMAIN, "intelbras", unique_id) is None

    client.status_data = make_status(
        zones=[make_zone(i, enabled=i in (0, 1, 2, 4)) for i in range(24)]
    )
    await refresh(hass, setup_integration)
    eid = entity_id(hass, BS_DOMAIN, "_zone_05_open")
    assert hass.states.get(eid).state == STATE_OFF

    client.status_data = make_status(
        zones=[make_zone(i, enabled=i in (0, 1, 2)) for i in range(24)]
    )
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == STATE_UNAVAILABLE

    # Re-enabled: back, not duplicated
    client.status_data = make_status(
        zones=[make_zone(i, enabled=i in (0, 1, 2, 4)) for i in range(24)]
    )
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == STATE_OFF


async def test_rf_failure_makes_zone_unavailable(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    eid = entity_id(hass, BS_DOMAIN, "_zone_01_open")
    client.on_push(push_bytes(1, 147, zone=1))  # RF supervision failure
    await hass.async_block_till_done()
    assert hass.states.get(eid).state == STATE_UNAVAILABLE

    client.on_push(push_bytes(3, 147, zone=1))  # restore
    await hass.async_block_till_done()
    assert hass.states.get(eid).state == STATE_OFF
