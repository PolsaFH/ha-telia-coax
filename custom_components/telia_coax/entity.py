"""Base entity for the Telia coax router."""
from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TeliaCoaxCoordinator


class TeliaCoaxEntity(CoordinatorEntity[TeliaCoaxCoordinator]):
    """An entity that belongs to the router's device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TeliaCoaxCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        info = coordinator.data["info"]
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            connections=(
                {(CONNECTION_NETWORK_MAC, format_mac(info["mac"]))}
                if info.get("mac")
                else set()
            ),
            name="Telia Coax",
            manufacturer=info.get("manufacturer"),
            model=info.get("product_class") or info.get("model"),
            sw_version=info.get("sw_version"),
            hw_version=info.get("hw_version"),
            serial_number=info.get("serial_number"),
        )
