"""Setup, unload and device registry tests."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.intelbras.const import DOMAIN

from .conftest import MAC


async def test_setup_and_unload(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    entry = setup_integration
    assert entry.state is ConfigEntryState.LOADED

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    hub = next(d for d in devices if (DOMAIN, MAC) in d.identifiers)
    zones = [d for d in devices if d is not hub]
    assert hub.name == "ANM 24 NET"
    assert hub.sw_version == "1.0.3"
    assert sorted(d.name for d in zones) == ["Cozinha", "Garagem", "Sala"]
    assert all(d.via_device_id == hub.id for d in zones)

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    # panel: alarm, energy, pgm, disable upstream; zones: 4 sensors + bypass each
    assert len(entities) == 4 + 3 * 5

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_stale_zone_devices_removed_at_setup(
    hass: HomeAssistant, client, config_entry: MockConfigEntry
) -> None:
    """A device for a zone that is no longer enabled goes away at setup."""
    config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, MAC)}
    )
    for zone in ("01", "07"):
        registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, f"{MAC}_zone_{zone}")},
            via_device_id=hub.id,
        )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    identifiers = {
        next(iter(d.identifiers))[1]
        for d in dr.async_entries_for_config_entry(registry, config_entry.entry_id)
    }
    assert identifiers == {MAC, f"{MAC}_zone_01", f"{MAC}_zone_02", f"{MAC}_zone_03"}


async def test_remove_device(
    hass: HomeAssistant, client, setup_integration: MockConfigEntry
) -> None:
    """Only a disabled zone's device can be deleted by hand."""
    from custom_components.intelbras import async_remove_config_entry_device

    from .conftest import make_status, make_zone, refresh

    entry = setup_integration
    registry = dr.async_get(hass)

    def device(identifier: str) -> dr.DeviceEntry:
        return next(
            d
            for d in dr.async_entries_for_config_entry(registry, entry.entry_id)
            if (DOMAIN, identifier) in d.identifiers
        )

    assert not await async_remove_config_entry_device(hass, entry, device(MAC))
    assert not await async_remove_config_entry_device(
        hass, entry, device(f"{MAC}_zone_01")
    )

    client.status_data = make_status(
        zones=[make_zone(i, enabled=i in (1, 2)) for i in range(24)]
    )
    await refresh(hass, entry)
    assert await async_remove_config_entry_device(hass, entry, device(f"{MAC}_zone_01"))


async def test_no_deprecated_api_use(
    hass: HomeAssistant, setup_integration: MockConfigEntry, caplog
) -> None:
    """HA logs "Detected that custom integration ..." for deprecated calls."""
    assert "Detected that custom integration 'intelbras'" not in caplog.text
