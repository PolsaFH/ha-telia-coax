"""Binary sensor platform for the Telia coax router."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import TeliaCoaxConfigEntry, TeliaCoaxCoordinator
from .entity import TeliaCoaxEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeliaCoaxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    data = coordinator.data
    entities: list[BinarySensorEntity] = [
        TeliaCoaxWanConnected(coordinator),
        TeliaCoaxCableModemOnline(coordinator),
    ]
    entities += [
        TeliaCoaxWifiRadio(coordinator, radio["alias"], radio["band"])
        for radio in data["radios"]
    ]
    if any(ssid["guest"] for ssid in data["ssids"]):
        entities.append(TeliaCoaxGuestWifi(coordinator))
    async_add_entities(entities)


class TeliaCoaxWanConnected(TeliaCoaxEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_name = "WAN connected"

    def __init__(self, coordinator: TeliaCoaxCoordinator) -> None:
        super().__init__(coordinator, "wan_connected")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data["wan"].get("connected")


class TeliaCoaxCableModemOnline(TeliaCoaxEntity, BinarySensorEntity):
    """On while the DOCSIS cable modem reports OPERATIONAL."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_name = "Cable modem online"

    def __init__(self, coordinator: TeliaCoaxCoordinator) -> None:
        super().__init__(coordinator, "cable_modem_online")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data["docsis"].get("operational")


class TeliaCoaxWifiRadio(TeliaCoaxEntity, BinarySensorEntity):
    """Whether one Wi-Fi radio (band) is up, with its channel details."""

    _attr_icon = "mdi:wifi"

    def __init__(
        self, coordinator: TeliaCoaxCoordinator, alias: str, band: str | None
    ) -> None:
        super().__init__(coordinator, f"wifi_{alias.lower()}")
        self._alias = alias
        self._attr_name = f"Wi-Fi {band or alias}"

    def _radio(self) -> dict[str, Any] | None:
        for radio in self.coordinator.data["radios"]:
            if radio["alias"] == self._alias:
                return radio
        return None

    @property
    def available(self) -> bool:
        return super().available and self._radio() is not None

    @property
    def is_on(self) -> bool | None:
        radio = self._radio()
        return radio["up"] if radio else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        radio = self._radio() or {}
        return {
            "channel": radio.get("channel"),
            "bandwidth": radio.get("bandwidth"),
            "standards": radio.get("standards"),
        }


class TeliaCoaxGuestWifi(TeliaCoaxEntity, BinarySensorEntity):
    """On while any guest Wi-Fi network is up."""

    _attr_icon = "mdi:wifi-star"
    _attr_name = "Guest Wi-Fi"

    def __init__(self, coordinator: TeliaCoaxCoordinator) -> None:
        super().__init__(coordinator, "guest_wifi")

    @property
    def is_on(self) -> bool:
        return any(s["up"] for s in self.coordinator.data["ssids"] if s["guest"])
