"""Alarm control panel tests."""

from __future__ import annotations

import pytest
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.const import ATTR_CODE, ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.intelbras.config_flow import CONF_REQUIRE_CODE
from custom_components.intelbras.protocol import OpenZoneError, WrongPasswordError

from .conftest import PIN, FakeClient, entity_id, make_status, make_zone, refresh


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, AlarmControlPanelState.DISARMED),
        ({"partitionAArmed": True}, AlarmControlPanelState.ARMED_AWAY),
        ({"partitionBArmed": True}, AlarmControlPanelState.ARMED_HOME),
        (
            {"partitionAArmed": True, "sirenTriggered": True},
            AlarmControlPanelState.TRIGGERED,
        ),
    ],
)
async def test_state(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    changes: dict[str, bool],
    state: AlarmControlPanelState,
) -> None:
    client.status_data = make_status(**changes)
    await refresh(hass, setup_integration)
    assert hass.states.get(entity_id(hass, ALARM_DOMAIN)).state == state


async def test_arm_home_needs_a_stay_zone(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    eid = entity_id(hass, ALARM_DOMAIN)
    features = hass.states.get(eid).attributes[ATTR_SUPPORTED_FEATURES]
    assert not features & AlarmControlPanelEntityFeature.ARM_HOME

    zones = [make_zone(i, stay=i == 0) for i in range(24)]
    client.status_data = make_status(zones=zones)
    await refresh(hass, setup_integration)
    features = hass.states.get(eid).attributes[ATTR_SUPPORTED_FEATURES]
    assert features & AlarmControlPanelEntityFeature.ARM_HOME


@pytest.mark.parametrize(
    ("service", "method", "kwargs"),
    [
        ("alarm_arm_away", "arm", {}),
        ("alarm_arm_home", "arm", {"stay": True}),
        ("alarm_disarm", "disarm", {}),
        ("alarm_trigger", "panic", {}),
    ],
)
async def test_actions(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    service: str,
    method: str,
    kwargs: dict[str, bool],
) -> None:
    # A stay zone, so arm home is offered
    client.status_data = make_status(
        zones=[make_zone(i, stay=i == 0) for i in range(24)]
    )
    await refresh(hass, setup_integration)
    await hass.services.async_call(
        ALARM_DOMAIN,
        service,
        {ATTR_ENTITY_ID: entity_id(hass, ALARM_DOMAIN), ATTR_CODE: "4321"},
        blocking=True,
    )
    getattr(client, method).assert_awaited_once_with("4321", **kwargs)


@pytest.mark.parametrize(
    ("exception", "key"),
    [
        (WrongPasswordError(), "wrong_password"),
        (OpenZoneError(), "open_zone"),
        (TimeoutError(), "communication_error"),
    ],
)
async def test_action_errors(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    exception: Exception,
    key: str,
) -> None:
    client.arm.side_effect = exception
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            ALARM_DOMAIN,
            "alarm_arm_away",
            {ATTR_ENTITY_ID: entity_id(hass, ALARM_DOMAIN), ATTR_CODE: "4321"},
            blocking=True,
        )
    assert err.value.translation_key == key


async def test_code_required(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    """Disarm without a code: HA's base class only checks arming."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            ALARM_DOMAIN,
            "alarm_disarm",
            {ATTR_ENTITY_ID: entity_id(hass, ALARM_DOMAIN)},
            blocking=True,
        )
    assert err.value.translation_key == "code_required"
    client.disarm.assert_not_awaited()


async def test_stored_code(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    """With Require PIN off, actions use the stored PIN."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_REQUIRE_CODE: False}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    eid = entity_id(hass, ALARM_DOMAIN)
    assert hass.states.get(eid).attributes["code_format"] is None
    await hass.services.async_call(
        ALARM_DOMAIN, "alarm_disarm", {ATTR_ENTITY_ID: eid}, blocking=True
    )
    client.disarm.assert_awaited_once_with(PIN)
