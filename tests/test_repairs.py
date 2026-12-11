"""Burglary repair (fix flow) tests."""

from __future__ import annotations

import pytest
from homeassistant.const import CONF_PIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.intelbras.config_flow import CONF_REQUIRE_CODE
from custom_components.intelbras.const import DOMAIN
from custom_components.intelbras.protocol import PanelBusyError, WrongPasswordError

from .conftest import PIN, FakeClient, push_bytes


@pytest.fixture
async def burglary(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    client.on_push(push_bytes(1, 130, 1))
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "burglary_1")


@pytest.mark.usefixtures("burglary")
async def test_disarm_with_pin(
    hass: HomeAssistant, client: FakeClient, hass_client: ClientSessionGenerator
) -> None:
    http = await hass_client()
    flow = await start_repair_fix_flow(http, DOMAIN, "burglary_1")
    assert flow["type"] == "form"
    assert flow["description_placeholders"] == {"zone": "Sala"}

    for exception, error in [
        (WrongPasswordError(), "invalid_auth"),
        (PanelBusyError("x"), "cannot_connect"),
        (KeyError("x"), "unknown"),
    ]:
        client.disarm.side_effect = exception
        flow = await process_repair_fix_flow(http, flow["flow_id"], {CONF_PIN: "0000"})
        assert flow["errors"] == {"base": error}

    client.disarm.side_effect = None
    flow = await process_repair_fix_flow(http, flow["flow_id"], {CONF_PIN: "4321"})
    assert flow["type"] == "create_entry"
    client.disarm.assert_awaited_with("4321")


async def test_disarm_with_stored_pin(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """With Require PIN off, the fix flow disarms right away."""
    hass.config_entries.async_update_entry(
        setup_integration, options={CONF_REQUIRE_CODE: False}
    )
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "repairs", {})
    client.on_push(push_bytes(1, 130, 1))
    await hass.async_block_till_done()

    http = await hass_client()
    flow = await start_repair_fix_flow(http, DOMAIN, "burglary_1")
    assert flow["type"] == "create_entry"
    client.disarm.assert_awaited_with(PIN)


@pytest.mark.usefixtures("burglary")
async def test_stored_pin_fails_falls_back_to_form(
    hass: HomeAssistant,
    client: FakeClient,
    setup_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    hass.config_entries.async_update_entry(
        setup_integration, options={CONF_REQUIRE_CODE: False}
    )
    await hass.async_block_till_done()
    client.disarm.side_effect = WrongPasswordError()
    flow = await start_repair_fix_flow(await hass_client(), DOMAIN, "burglary_1")
    assert flow["type"] == "form"


async def test_issue_gone_falls_back_to_zone_number(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    from custom_components.intelbras.repairs import async_create_fix_flow

    flow = await async_create_fix_flow(hass, "burglary_9", None)
    assert flow._placeholders == {"zone": "9"}
