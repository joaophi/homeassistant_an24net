"""Config, reconfigure, reauth and options flow tests."""

from __future__ import annotations

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PIN, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.intelbras.config_flow import CONF_REQUIRE_CODE
from custom_components.intelbras.const import DOMAIN
from custom_components.intelbras.protocol import (
    PanelBusyError,
    PanelNotConnectedError,
    WrongPasswordError,
)

from .conftest import ENTRY_DATA, MAC, PIN, FakeClient

USER_INPUT = {
    CONF_HOST: "192.168.1.2",
    CONF_PORT: 9009,
    CONF_MAC: "AA-BB-CC-DD-EE-FF",  # formatted on the way in
    CONF_PIN: PIN,
}

ERRORS = [
    (WrongPasswordError(), "invalid_auth"),
    (PanelNotConnectedError("Central não conectada"), "cannot_connect"),
    (PanelBusyError("Outro dispositivo conectado"), "cannot_connect"),
    (TimeoutError(), "cannot_connect"),
    (ConnectionRefusedError(), "cannot_connect"),
    (ValueError("Invalid sync data"), "unknown"),
]


async def test_user_flow(hass: HomeAssistant, client: FakeClient) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REQUIRE_CODE: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ANM 24 NET"
    assert result["data"] == {**USER_INPUT, CONF_MAC: MAC}
    assert result["options"] == {CONF_REQUIRE_CODE: False}
    assert result["result"].unique_id == MAC


@pytest.mark.parametrize(("exception", "error"), ERRORS)
async def test_user_flow_errors(
    hass: HomeAssistant, client: FakeClient, exception: Exception, error: str
) -> None:
    client.sync.side_effect = exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}, data=USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    # Recovers once the panel answers
    client.sync.side_effect = client._sync
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["step_id"] == "options"


async def test_user_flow_no_name(hass: HomeAssistant, client: FakeClient) -> None:
    """A panel without a name still gets a title."""

    async def no_name(type: int, indexes: bytes = b"\x00") -> list[str]:
        return []

    client.sync.side_effect = no_name
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}, data=USER_INPUT
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REQUIRE_CODE: True}
    )
    assert result["title"] == "Intelbras"


async def test_user_flow_already_configured(
    hass: HomeAssistant, client: FakeClient, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}, data=USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    entry = setup_integration
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new = {CONF_HOST: "10.0.0.5", CONF_PORT: 9010, CONF_PIN: "9999"}
    client.sync.side_effect = WrongPasswordError()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**new, CONF_REQUIRE_CODE: False}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    client.sync.side_effect = client._sync
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**new, CONF_REQUIRE_CODE: False}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {**ENTRY_DATA, **new}
    assert entry.options == {CONF_REQUIRE_CODE: False}


async def test_reauth(
    hass: HomeAssistant, client: FakeClient, setup_integration: MockConfigEntry
) -> None:
    entry = setup_integration
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"] == {"name": "ANM 24 NET"}

    client.sync.side_effect = WrongPasswordError()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PIN: "0000"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    client.sync.side_effect = client._sync
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PIN: "5678"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**ENTRY_DATA, CONF_PIN: "5678"}


async def test_options_flow(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    entry = setup_integration
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_REQUIRE_CODE: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_REQUIRE_CODE: False}
