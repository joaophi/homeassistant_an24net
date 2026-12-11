from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import AMTCoordinator
from .entity import AMTEntity, translate_errors

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry[AMTCoordinator],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entry."""
    coordinator = config_entry.runtime_data
    entities: list[SwitchEntity] = [AMTPGMSwitch(coordinator)]
    if coordinator.client.is_proxy:
        entities.append(AMTDisableUpstreamSwitch(coordinator))
    async_add_entities(entities)

    enabled_zones: set[int] = set()

    def _check_device() -> None:
        current_devices = {
            i
            for i, zone in enumerate(config_entry.runtime_data.data["status"]["zones"])
            if zone["enabled"]
        }
        new_devices = current_devices - enabled_zones
        # Forget disabled zones, so their entities come back if re-enabled
        enabled_zones.intersection_update(current_devices)
        enabled_zones.update(new_devices)
        for i in new_devices:
            async_add_entities([AMTAnnulledSwitch(config_entry.runtime_data, i)])

    _check_device()
    config_entry.async_on_unload(
        config_entry.runtime_data.async_add_listener(_check_device)
    )


class AMTPGMSwitch(AMTEntity, SwitchEntity):  # pyright: ignore[reportIncompatibleVariableOverride]
    def __init__(self, coordinator: AMTCoordinator) -> None:
        super().__init__(coordinator, key="pgm")
        self._attr_translation_key = "pgm"

        self._attr_is_on = coordinator.data["status"]["pgm"]

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        with translate_errors():
            await self.coordinator.client.pgm(on=True)
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        with translate_errors():
            await self.coordinator.client.pgm(on=False)
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._attr_is_on = self.coordinator.data["status"]["pgm"]
        self.async_write_ha_state()


class AMTAnnulledSwitch(AMTEntity, SwitchEntity):  # pyright: ignore[reportIncompatibleVariableOverride]
    def __init__(self, coordinator: AMTCoordinator, index: int) -> None:
        super().__init__(coordinator, key="annulled", zone=index)
        self._index = index
        self._attr_translation_key = "annulled"
        self._attr_entity_category = EntityCategory.CONFIG

        self._attr_is_on = coordinator.data["status"]["zones"][index]["annulled"]

    @property
    @override
    def available(self) -> bool:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return if the zone is enabled.

        Deliberately ignores RF supervision: bypassing a zone that lost RF
        communication is exactly what you want to do while it is down.
        """
        return super().available and self.coordinator.zone_enabled(self._index)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        annuled = [
            i + 1
            for i, zone in enumerate(self.coordinator.data["status"]["zones"])
            if zone["annulled"]
        ]
        annuled.append(self._index + 1)
        with translate_errors():
            await self.coordinator.client.bypass(annuled)
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        annuled = [
            i + 1
            for i, zone in enumerate(self.coordinator.data["status"]["zones"])
            if zone["annulled"]
        ]
        if (self._index + 1) in annuled:
            annuled.remove(self._index + 1)
        with translate_errors():
            await self.coordinator.client.bypass(annuled)
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        state = self.coordinator.data["status"]["zones"][self._index]
        self._attr_is_on = state["annulled"]
        self.async_write_ha_state()


def _upstream_disabled(coordinator: AMTCoordinator) -> bool | None:
    """Whether upstream push is off; None (unknown) when not through the proxy."""
    upstream_push = coordinator.data["status"]["upstream_push"]
    return None if upstream_push is None else not upstream_push


class AMTDisableUpstreamSwitch(AMTEntity, SwitchEntity):  # pyright: ignore[reportIncompatibleVariableOverride]
    """Switch to disable proxy upstream push forwarding to Intelbras cloud."""

    def __init__(self, coordinator: AMTCoordinator) -> None:
        super().__init__(coordinator, key="disable_upstream")
        self._attr_translation_key = "disable_upstream"
        self._attr_entity_category = EntityCategory.CONFIG
        self._attr_is_on = _upstream_disabled(coordinator)

    def _check_proxy(self) -> None:
        if not self.coordinator.client.is_proxy:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_proxied",
            )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Disable upstream push forwarding."""
        self._check_proxy()
        with translate_errors():
            await self.coordinator.client.set_upstream_push(enabled=False)
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Enable upstream push forwarding."""
        self._check_proxy()
        with translate_errors():
            await self.coordinator.client.set_upstream_push(enabled=True)
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._attr_is_on = _upstream_disabled(self.coordinator)
        self.async_write_ha_state()
