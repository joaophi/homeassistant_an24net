"""The Alarme Intelbras integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import AMTCoordinator
from .protocol import ClientAMT

PLATFORMS: list[Platform] = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[AMTCoordinator],
) -> bool:
    """Set up Alarme Intelbras from a config entry."""
    client = ClientAMT(
        entry.data["host"],
        entry.data["port"],
        entry.data["mac"],
        entry.data["pin"],
    )
    entry.async_create_background_task(hass, client.run(), "client.run")

    coordinator = AMTCoordinator(hass, client)
    entry.runtime_data = coordinator
    await coordinator.async_config_entry_first_refresh()

    # Register the panel up front so zone devices can link to it by device id.
    # pyright can't type HA's PEP 661 `Undefined` sentinel yet (HA 2026.12+).
    hub = dr.async_get(hass).async_get_or_create_from_info(  # pyright: ignore[reportUnknownMemberType]
        config_entry_id=entry.entry_id, device_info=coordinator.device_info
    )
    coordinator.hub_device_id = hub.id
    coordinator.entry_id = entry.entry_id
    _remove_stale_zone_devices(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


def _enabled_zone_identifiers(coordinator: AMTCoordinator) -> set[tuple[str, str]]:
    return {
        coordinator.zone_identifier(i) for i in range(24) if coordinator.zone_enabled(i)
    }


def _remove_stale_zone_devices(
    hass: HomeAssistant, entry: ConfigEntry[AMTCoordinator], coordinator: AMTCoordinator
) -> None:
    """Remove devices of zones that are no longer enabled on the panel.

    Only at setup, not on every poll, so a bad status read can't wipe the zones
    (and their areas and names) while running.
    """
    device_registry = dr.async_get(hass)
    keep = _enabled_zone_identifiers(coordinator) | {(DOMAIN, coordinator.mac)}
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if not device.identifiers & keep:
            device_registry.async_remove_device(device.id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    entry: ConfigEntry[AMTCoordinator],
    device: dr.DeviceEntry,
) -> bool:
    """Allow deleting a zone device by hand, but only once the zone is disabled."""
    coordinator = entry.runtime_data
    keep = _enabled_zone_identifiers(coordinator) | {(DOMAIN, coordinator.mac)}
    return not device.identifiers & keep


async def async_unload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[AMTCoordinator],
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
