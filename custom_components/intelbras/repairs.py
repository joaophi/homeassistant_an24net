"""Repair flows for the Alarme Intelbras integration."""

from __future__ import annotations

import logging
from typing import Any, cast

import probatio
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .config_flow import CONF_REQUIRE_CODE
from .const import DOMAIN
from .coordinator import AMTCoordinator
from .protocol import CONNECTION_ERRORS, WrongPasswordError

_LOGGER = logging.getLogger(__name__)


class BurglaryRepairFlow(RepairsFlow):
    """Repair flow to disarm the alarm after a burglary event."""

    def __init__(
        self,
        coordinator: AMTCoordinator,
        config_entry: ConfigEntry[AMTCoordinator],
        placeholders: dict[str, str],
    ) -> None:
        super().__init__()
        self._coordinator = coordinator
        self._config_entry = config_entry
        self._placeholders = placeholders

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the disarm step."""
        if not self._config_entry.options.get(CONF_REQUIRE_CODE, True):
            try:
                await self._coordinator.client.disarm(self._config_entry.data[CONF_PIN])
                return self.async_create_entry(data={})
            except Exception:
                # Fall back to asking for the PIN
                _LOGGER.debug("Disarm with the stored PIN failed", exc_info=True)

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._coordinator.client.disarm(user_input[CONF_PIN])
                return self.async_create_entry(data={})
            except WrongPasswordError:
                errors["base"] = "invalid_auth"
            except CONNECTION_ERRORS:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error disarming the alarm")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema({probatio.Required(CONF_PIN): str}),
            description_placeholders=self._placeholders,
            errors=errors,
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create a fix flow for a repair issue."""
    entries = hass.config_entries.async_entries(DOMAIN)
    entry = cast("ConfigEntry[AMTCoordinator]", entries[0])
    # Custom fix flows don't get the issue's placeholders (the zone name) for free
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    placeholders = dict(issue.translation_placeholders or {}) if issue else {}
    placeholders.setdefault("zone", issue_id.removeprefix("burglary_"))
    return BurglaryRepairFlow(entry.runtime_data, entry, placeholders)
