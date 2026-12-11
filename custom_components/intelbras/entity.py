"""Base entity for the Alarme Intelbras integration."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AMTCoordinator
from .protocol import OpenZoneError, WrongPasswordError


class AMTEntity(CoordinatorEntity[AMTCoordinator]):
    """Entity on the panel, or on one of its zones when zone is given.

    unique_id is `<mac>[_zone_NN][_<key>]`, the format every entity has used
    since the start: don't change it, or entities get recreated.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AMTCoordinator,
        key: str | None,
        zone: int | None = None,
    ) -> None:
        super().__init__(coordinator, context=zone)
        unique_id = coordinator.mac
        if zone is None:
            self._attr_device_info = coordinator.device_info
        else:
            unique_id += f"_zone_{zone + 1:02}"
            self._attr_device_info = coordinator.zone_device_info(zone)
        if key is not None:
            unique_id += f"_{key}"
        self._attr_unique_id = unique_id


@contextmanager
def translate_errors() -> Generator[None]:
    """Turn panel errors raised by an action into translated HA errors."""
    try:
        yield
    except HomeAssistantError:
        raise
    except WrongPasswordError as ex:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="wrong_password"
        ) from ex
    except OpenZoneError as ex:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="open_zone"
        ) from ex
    except Exception as ex:
        # Timeouts, connection loss and the bare Exceptions protocol.py raises
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="communication_error",
            translation_placeholders={"error": str(ex) or type(ex).__name__},
        ) from ex
