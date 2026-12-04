"""Device tracker platform: one presence entity per client the router sees.

A client becomes a `device_tracker` the first time the router lists it as
active. It is "home" while the router lists it, and stays home for
CONSIDER_HOME_SECONDS after it drops off, so a phone that briefly sleeps its
Wi-Fi radio doesn't flap to "away". Trackers are kept (and report "away")
once a device leaves.
"""
from __future__ import annotations

from homeassistant.components.device_tracker import ScannerEntity, SourceType
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import TeliaCoaxConfigEntry, TeliaCoaxCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeliaCoaxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    tracked: set[str] = set()

    @callback
    def _add_new_trackers() -> None:
        new = [
            TeliaCoaxDeviceTracker(coordinator, mac)
            for mac in coordinator.seen_macs()
            if mac not in tracked
        ]
        tracked.update(entity.mac_address for entity in new)
        if new:
            async_add_entities(new)

    _add_new_trackers()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_trackers))


class TeliaCoaxDeviceTracker(CoordinatorEntity[TeliaCoaxCoordinator], ScannerEntity):
    """Presence of a single client, keyed by its MAC address."""

    _attr_source_type = SourceType.ROUTER

    def __init__(self, coordinator: TeliaCoaxCoordinator, mac: str) -> None:
        super().__init__(coordinator)
        self._mac = mac
        # ScannerEntity uses mac_address as the unique_id.
        self._attr_mac_address = mac
        # Keep the last known name/IP, so they stay stable while the client
        # is briefly gone (inside the grace window).
        record = coordinator.client_record(mac)
        self._hostname: str | None = record.get("hostname") if record else None
        self._ip: str | None = record.get("ip") if record else None

    @callback
    def _handle_coordinator_update(self) -> None:
        record = self.coordinator.client_record(self._mac)
        if record:
            self._hostname = record.get("hostname") or self._hostname
            self._ip = record.get("ip") or self._ip
        super()._handle_coordinator_update()

    @property
    def is_connected(self) -> bool:
        return self.coordinator.is_home(self._mac)

    @property
    def ip_address(self) -> str | None:
        return self._ip

    @property
    def hostname(self) -> str | None:
        return self._hostname

    @property
    def name(self) -> str:
        return self._hostname or self._mac
