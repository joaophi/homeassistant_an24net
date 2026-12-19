"""The Alarme Intelbras integration."""

from __future__ import annotations

import logging
from datetime import timedelta
from itertools import batched
from time import monotonic
from typing import TypedDict, override

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .protocol import (
    CID_EVENT_TYPES,
    SYNC_NAME,
    SYNC_ZONE,
    ClientAMT,
    EventRecord,
    Status,
    WrongPasswordError,
    parse_push_event,
)

_LOGGER = logging.getLogger(__name__)

MESSAGES_RESYNC = 1800  # s, refresh names after a successful read
MESSAGES_RETRY = 60  # s, retry after a failed read (e.g. panel not connected yet)


class Messages(TypedDict):
    name: str
    zones: list[str]


class Data(TypedDict):
    messages: Messages
    status: Status


class AMTCoordinator(DataUpdateCoordinator[Data]):
    def __init__(
        self,
        hass: HomeAssistant,
        client: ClientAMT,
    ) -> None:
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            hass,
            _LOGGER,
            name="Alarme AMT",
            update_interval=timedelta(seconds=5),
        )
        self.client = client
        self.__messages: Messages = {
            "name": "AN24Net",
            "zones": [f"Zone {index + 1:02}" for index in range(24)],
        }
        self.__events: list[EventRecord] = []
        self.__last_failed = False
        self.__messages_next_sync = 0.0
        self.__low_battery_zones: set[int] | None = None
        self.rf_failure_zones: set[int] = set()
        self.hub_device_id: str | None = None
        self.entry_id: str | None = None  # set by setup once the devices exist
        self.client.on_push = self._handle_push

    @callback
    def _handle_push(self, data: bytes) -> None:
        """Handle a PUSH_COMMAND from the alarm panel."""
        try:
            event = parse_push_event(data)
            rf_before = set(self.rf_failure_zones)
            self._process_repair_event(event)
            self._apply_push_to_status(event)
            if self.rf_failure_zones != rf_before:
                self.async_update_listeners()
        except Exception:
            _LOGGER.warning(
                "Failed to parse push event: %s", data.hex(":"), exc_info=True
            )

    @callback
    def _apply_push_to_status(self, event: EventRecord) -> None:
        """Update coordinator status from a push event."""
        status = self.data["status"]
        event_type = CID_EVENT_TYPES.get((event["qualifier"], event["code"]))
        zone = event["zone"]

        if event_type == "arm":
            status["partitionAArmed"] = True
        elif event_type == "arm_stay":
            status["partitionAArmed"] = False
            status["partitionBArmed"] = True
        elif event_type == "disarm":
            status["partitionAArmed"] = False
            status["partitionBArmed"] = False
            status["sirenTriggered"] = False
        elif event_type == "burglary" and 1 <= zone <= 24:
            status["zones"][zone - 1]["violated"] = True
            status["sirenTriggered"] = True
        elif event_type == "burglary_restore" and 1 <= zone <= 24:
            status["zones"][zone - 1]["violated"] = False
        elif event_type == "power_failure":
            status["no_energy"] = True
        elif event_type == "power_restore":
            status["no_energy"] = False
        elif event_type == "low_battery" and 1 <= zone <= 24:
            status["zones"][zone - 1]["low_battery"] = True
        elif event_type == "battery_restore" and 1 <= zone <= 24:
            status["zones"][zone - 1]["low_battery"] = False
        elif event_type == "pgm_activate":
            status["pgm"] = True
        elif event_type == "pgm_deactivate":
            status["pgm"] = False
        else:
            return

        self.async_set_updated_data(self.data)

    @property
    def events(self) -> list[EventRecord]:
        """Last fetched ring buffer contents, newest first."""
        return self.__events

    @property
    def mac(self) -> str:
        """Formatted MAC address, used as the hub device identifier."""
        return format_mac(self.client.mac.hex(":"))

    @property
    def device_info(self) -> DeviceInfo:
        """Device info for the alarm panel itself."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.mac)},
            connections={(CONNECTION_NETWORK_MAC, self.mac)},
            name=self.data["messages"]["name"],
            manufacturer="Intelbras",
            model="AN-24 Net",
            sw_version=str(self.data["status"]["version"]),
        )

    def zone_identifier(self, index: int) -> tuple[str, str]:
        """Device registry identifier of a zone (0-based index)."""
        return (DOMAIN, f"{self.mac}_zone_{index + 1:02}")

    def zone_device_info(self, index: int) -> DeviceInfo:
        """Device info for a zone (0-based index), linked to the panel."""
        return DeviceInfo(
            identifiers={self.zone_identifier(index)},
            name=self.data["messages"]["zones"][index] or f"Zone {index + 1:02}",
            via_device_id=self.hub_device_id,
        )

    def zone_enabled(self, index: int) -> bool:
        """Whether a zone (0-based index) is enabled on the panel."""
        return self.data["status"]["zones"][index]["enabled"]

    def zone_available(self, index: int) -> bool:
        """Whether a zone (0-based index) is enabled and reporting over RF."""
        return self.zone_enabled(index) and (index + 1) not in self.rf_failure_zones

    def _zone_name(self, zone: int) -> str:
        """Get the display name for a zone number."""
        if 1 <= zone <= 24:
            return self.__messages["zones"][zone - 1] or f"Zone {zone:02}"
        return f"Zone {zone:02}"

    @callback
    def _process_repair_event(self, event: EventRecord) -> None:
        """Create or delete repair issues based on event type."""
        event_type = CID_EVENT_TYPES.get((event["qualifier"], event["code"]))
        zone = event["zone"]

        if event_type == "rf_supervision_failure" and zone:
            self.rf_failure_zones.add(zone)
            self._create_zone_issue("rf_supervision_failure", zone)
        elif event_type == "rf_supervision_restore" and zone:
            self.rf_failure_zones.discard(zone)
            async_delete_issue(self.hass, DOMAIN, f"rf_supervision_failure_{zone}")
        elif event_type == "system_battery_low":
            async_create_issue(
                self.hass,
                DOMAIN,
                "system_battery_low",
                is_fixable=False,
                severity=IssueSeverity.WARNING,
                translation_key="system_battery_low",
            )
        elif event_type == "system_battery_restore":
            async_delete_issue(self.hass, DOMAIN, "system_battery_low")
        elif event_type == "burglary" and zone:
            async_create_issue(
                self.hass,
                DOMAIN,
                f"burglary_{zone}",
                is_fixable=True,
                severity=IssueSeverity.CRITICAL,
                translation_key="burglary",
                translation_placeholders={"zone": self._zone_name(zone)},
            )
        elif event_type == "burglary_restore" and zone:
            async_delete_issue(self.hass, DOMAIN, f"burglary_{zone}")
        elif event_type == "disarm":
            for i in range(1, 25):
                async_delete_issue(self.hass, DOMAIN, f"burglary_{i}")

    @callback
    def _create_zone_issue(self, issue_type: str, zone: int) -> None:
        """Create a repair issue for a zone."""
        async_create_issue(
            self.hass,
            DOMAIN,
            f"{issue_type}_{zone}",
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key=issue_type,
            translation_placeholders={"zone": self._zone_name(zone)},
        )

    def _scan_unresolved_issues(self, enabled_zones: set[int]) -> None:
        """Scan the ring buffer for unresolved RF and system issues.

        low_battery is reconciled directly from the live status bitmask in
        _async_update_data, so no ring-buffer scan is needed for it.
        """
        rf_status: dict[int, str] = {}
        system_battery: str | None = None

        for event in self.__events:  # newest first
            zone = event["zone"]
            event_type = CID_EVENT_TYPES.get((event["qualifier"], event["code"]))
            if (
                event_type in ("system_battery_low", "system_battery_restore")
                and system_battery is None
            ):
                system_battery = event_type
            if zone == 0:
                continue
            if (
                event_type in ("rf_supervision_failure", "rf_supervision_restore")
                and zone not in rf_status
            ):
                rf_status[zone] = event_type

        self.rf_failure_zones = {
            zone
            for zone, event_type in rf_status.items()
            if event_type == "rf_supervision_failure" and zone in enabled_zones
        }
        for zone in range(1, 25):
            if zone in self.rf_failure_zones:
                self._create_zone_issue("rf_supervision_failure", zone)
            else:
                async_delete_issue(self.hass, DOMAIN, f"rf_supervision_failure_{zone}")

        if system_battery == "system_battery_low":
            async_create_issue(
                self.hass,
                DOMAIN,
                "system_battery_low",
                is_fixable=False,
                severity=IssueSeverity.WARNING,
                translation_key="system_battery_low",
            )
        else:
            async_delete_issue(self.hass, DOMAIN, "system_battery_low")

    async def _sync_messages(self) -> None:
        """Fetch device name and zone labels from the panel."""
        try:
            [name] = await self.client.sync(SYNC_NAME)

            zones: list[str] = []
            for indexes in batched(range(24), n=8):
                data = await self.client.sync(SYNC_ZONE, bytes(indexes))
                zones.extend(data)

            messages: Messages = {
                "name": name,
                "zones": zones,
            }
        except Exception as ex:  # noqa: BLE001 - best effort, defaults are fine
            self.__messages_next_sync = monotonic() + MESSAGES_RETRY
            _LOGGER.warning("Failed to fetch device names, using defaults: %r", ex)
            return

        self.__messages_next_sync = monotonic() + MESSAGES_RESYNC
        if messages != self.__messages:
            self.__messages = messages
            self._update_device_names()

    @callback
    def _update_device_names(self) -> None:
        """Rename the panel and zone devices that already exist.

        Device names only come from DeviceInfo when the entities are created, so
        names read later (panel not connected at startup, renamed on the panel)
        would otherwise only show up after a reload. A name set in HA by the user
        (name_by_user) is a separate field and is left alone.
        """
        if self.entry_id is None:  # first read at setup: no devices yet
            return
        registry = dr.async_get(self.hass)
        names = {(DOMAIN, self.mac): self.__messages["name"]}
        for index in range(24):
            names[self.zone_identifier(index)] = self._zone_name(index + 1)
        for identifier, name in names.items():
            if device := registry.async_get_device_by_identifier(
                identifier, self.entry_id
            ):
                # pyright can't type HA's PEP 661 `Undefined` sentinel yet (HA 2026.12+).
                registry.async_update_device(device.id, name=name)  # pyright: ignore[reportUnknownMemberType]

    async def _sync_events(self, status: Status | None = None) -> None:
        """Fetch event log and scan for unresolved issues."""
        try:
            self.__events = await self.client.fetch_events()
            if status is None:
                status = await self.client.status()
            enabled_zones = {
                i + 1 for i, z in enumerate(status["zones"]) if z["enabled"]
            }
            self._scan_unresolved_issues(enabled_zones)
        except Exception as ex:  # noqa: BLE001 - best effort, retried on reconnect
            _LOGGER.warning("Failed to fetch event log: %r", ex)

    @override
    async def _async_setup(self) -> None:
        await self._sync_messages()
        await self._sync_events()

    @override
    async def _async_update_data(self) -> Data:
        try:
            data = await self.client.status()
        except WrongPasswordError as ex:
            self.__last_failed = True
            raise ConfigEntryAuthFailed from ex
        except Exception as ex:
            self.__last_failed = True
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(ex) or type(ex).__name__},
            ) from ex

        if self.__last_failed:
            self.__last_failed = False
            _LOGGER.info("Connection recovered, re-fetching events and messages")
            await self._sync_messages()
            await self._sync_events(data)
        elif monotonic() >= self.__messages_next_sync:
            await self._sync_messages()

        current_low_battery = {
            i + 1
            for i, zone in enumerate(data["zones"])
            if zone["enabled"] and zone["low_battery"]
        }
        if self.__low_battery_zones is None:
            for zone_num in range(1, 25):
                if zone_num not in current_low_battery:
                    async_delete_issue(self.hass, DOMAIN, f"low_battery_{zone_num}")
            for zone_num in current_low_battery:
                self._create_zone_issue("low_battery", zone_num)
        else:
            for zone_num in current_low_battery - self.__low_battery_zones:
                self._create_zone_issue("low_battery", zone_num)
            for zone_num in self.__low_battery_zones - current_low_battery:
                async_delete_issue(self.hass, DOMAIN, f"low_battery_{zone_num}")
        self.__low_battery_zones = current_low_battery

        return {
            "status": data,
            "messages": self.__messages,
        }
