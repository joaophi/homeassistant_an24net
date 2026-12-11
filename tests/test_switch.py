"""Switch tests."""

from __future__ import annotations

import pytest
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.intelbras.protocol import PanelBusyError

from .conftest import FakeClient, entity_id, make_status, make_zone, refresh


async def turn(hass: HomeAssistant, service: str, eid: str) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: eid}, blocking=True
    )


async def test_pgm(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    eid = entity_id(hass, SWITCH_DOMAIN, "_pgm")
    assert hass.states.get(eid).state == STATE_OFF

    await turn(hass, SERVICE_TURN_ON, eid)
    client.pgm.assert_awaited_with(on=True)
    assert hass.states.get(eid).state == STATE_ON

    await turn(hass, SERVICE_TURN_OFF, eid)
    client.pgm.assert_awaited_with(on=False)
    assert hass.states.get(eid).state == STATE_OFF

    client.status_data = make_status(pgm=True)
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == STATE_ON


async def test_bypass(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    """Bypass sends the full list of bypassed zones."""
    client.status_data = make_status(
        zones=[make_zone(i, annulled=i == 2) for i in range(24)]
    )
    await refresh(hass, setup_integration)
    eid = entity_id(hass, SWITCH_DOMAIN, "_zone_01_annulled")
    assert hass.states.get(eid).state == STATE_OFF
    assert (
        hass.states.get(entity_id(hass, SWITCH_DOMAIN, "_zone_03_annulled")).state
        == STATE_ON
    )

    await turn(hass, SERVICE_TURN_ON, eid)
    client.bypass.assert_awaited_with([3, 1])
    assert hass.states.get(eid).state == STATE_ON

    await turn(hass, SERVICE_TURN_OFF, eid)
    client.bypass.assert_awaited_with([3])
    assert hass.states.get(eid).state == STATE_OFF


async def test_bypass_available_while_rf_lost(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    """A zone that lost RF can still be bypassed; a disabled one can't."""
    from .conftest import push_bytes

    eid = entity_id(hass, SWITCH_DOMAIN, "_zone_01_annulled")
    client.on_push(push_bytes(1, 147, zone=1))
    await hass.async_block_till_done()
    assert hass.states.get(eid).state == STATE_OFF

    client.status_data = make_status(
        zones=[make_zone(i, enabled=i in (1, 2)) for i in range(24)]
    )
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == "unavailable"


async def test_disable_upstream(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    eid = entity_id(hass, SWITCH_DOMAIN, "_disable_upstream")
    assert hass.states.get(eid).state == STATE_OFF  # upstream push is on

    await turn(hass, SERVICE_TURN_ON, eid)
    client.set_upstream_push.assert_awaited_with(enabled=False)
    assert hass.states.get(eid).state == STATE_ON

    await turn(hass, SERVICE_TURN_OFF, eid)
    client.set_upstream_push.assert_awaited_with(enabled=True)

    # No longer through the proxy: state unknown, and actions refused
    client.is_proxy = False
    client.status_data = make_status(upstream_push=None)
    await refresh(hass, setup_integration)
    assert hass.states.get(eid).state == STATE_UNKNOWN
    with pytest.raises(HomeAssistantError) as err:
        await turn(hass, SERVICE_TURN_ON, eid)
    assert err.value.translation_key == "not_proxied"


async def test_no_upstream_switch_without_proxy(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    client.is_proxy = False
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert (
        er.async_get(hass).async_get_entity_id(
            SWITCH_DOMAIN, "intelbras", "aa:bb:cc:dd:ee:ff_disable_upstream"
        )
        is None
    )


@pytest.mark.parametrize(
    ("exception", "key"),
    [
        (PanelBusyError("Outro dispositivo conectado"), "communication_error"),
        (HomeAssistantError("passed through"), None),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    exception: Exception,
    key: str | None,
) -> None:
    client.pgm.side_effect = exception
    eid = entity_id(hass, SWITCH_DOMAIN, "_pgm")
    with pytest.raises(HomeAssistantError) as err:
        await turn(hass, SERVICE_TURN_ON, eid)
    assert err.value.translation_key == key
    assert hass.states.get(eid).state == STATE_OFF
