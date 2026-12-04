"""Sensor platform for the Telia coax router."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import TeliaCoaxConfigEntry, TeliaCoaxCoordinator
from .entity import TeliaCoaxEntity


@dataclass(frozen=True, kw_only=True)
class TeliaCoaxSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]


def _count(data: dict[str, Any], link_type: str) -> int:
    return sum(1 for c in data["clients"] if c["link_type"] == link_type)


SENSORS: tuple[TeliaCoaxSensorDescription, ...] = (
    # --- System ---
    TeliaCoaxSensorDescription(
        key="last_restart",
        name="Last restart",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["system"].get("boot_time"),
    ),
    TeliaCoaxSensorDescription(
        key="memory_used",
        name="Memory usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["system"].get("memory_used"),
    ),
    TeliaCoaxSensorDescription(
        key="load_average",
        name="Load average",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["system"].get("load_1m"),
    ),
    TeliaCoaxSensorDescription(
        key="temperature",
        name="Temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["system"].get("temperature"),
    ),
    TeliaCoaxSensorDescription(
        key="reboot_count",
        name="Reboot count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["system"].get("reboot_count"),
    ),
    # --- Internet (WAN) ---
    TeliaCoaxSensorDescription(
        key="wan_ip",
        name="WAN IP address",
        value_fn=lambda d: d["wan"].get("ipv4"),
    ),
    TeliaCoaxSensorDescription(
        key="wan_ipv6",
        name="WAN IPv6 address",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["wan"].get("ipv6"),
    ),
    TeliaCoaxSensorDescription(
        key="wan_gateway",
        name="WAN gateway",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["wan"].get("gateway"),
    ),
    TeliaCoaxSensorDescription(
        key="wan_connected_since",
        name="WAN connected since",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["wan"].get("connected_since"),
    ),
    TeliaCoaxSensorDescription(
        key="download_speed",
        name="Download speed",
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: d["wan"].get("rx_mbps"),
    ),
    TeliaCoaxSensorDescription(
        key="upload_speed",
        name="Upload speed",
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: d["wan"].get("tx_mbps"),
    ),
    TeliaCoaxSensorDescription(
        key="wan_data_received",
        name="WAN data received",
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d["wan"].get("rx_bytes"),
    ),
    TeliaCoaxSensorDescription(
        key="wan_data_sent",
        name="WAN data sent",
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d["wan"].get("tx_bytes"),
    ),
    # --- Clients ---
    TeliaCoaxSensorDescription(
        key="wireless_clients",
        name="Wireless clients",
        native_unit_of_measurement="clients",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: _count(d, "Wi-Fi"),
    ),
    TeliaCoaxSensorDescription(
        key="wired_clients",
        name="Wired clients",
        native_unit_of_measurement="clients",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: _count(d, "Wire"),
    ),
    # --- Cable (DOCSIS) ---
    TeliaCoaxSensorDescription(
        key="cable_modem_status",
        name="Cable modem status",
        value_fn=lambda d: d["docsis"].get("status"),
    ),
    TeliaCoaxSensorDescription(
        key="downstream_power",
        name="Downstream power",
        native_unit_of_measurement="dBmV",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["docsis"].get("downstream_power_avg"),
    ),
    TeliaCoaxSensorDescription(
        key="downstream_snr",
        name="Downstream SNR (lowest)",
        native_unit_of_measurement="dB",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["docsis"].get("downstream_snr_min"),
    ),
    TeliaCoaxSensorDescription(
        key="upstream_power",
        name="Upstream power",
        native_unit_of_measurement="dBmV",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["docsis"].get("upstream_power_avg"),
    ),
    TeliaCoaxSensorDescription(
        key="uncorrectable_codewords",
        name="Uncorrectable codewords",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["docsis"].get("uncorrectable_codewords"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeliaCoaxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        TeliaCoaxSensor(coordinator, description) for description in SENSORS
    ]
    entities += [
        TeliaCoaxDeviceListSensor(coordinator),
        TeliaCoaxChannelSensor(coordinator, "downstream"),
        TeliaCoaxChannelSensor(coordinator, "upstream"),
    ]
    async_add_entities(entities)


class TeliaCoaxSensor(TeliaCoaxEntity, SensorEntity):
    entity_description: TeliaCoaxSensorDescription

    def __init__(
        self, coordinator: TeliaCoaxCoordinator, description: TeliaCoaxSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)


class TeliaCoaxDeviceListSensor(TeliaCoaxEntity, SensorEntity):
    """Every active client in one entity, with link and signal details."""

    _attr_name = "Connected devices"
    _attr_icon = "mdi:devices"
    _attr_native_unit_of_measurement = "clients"
    _attr_state_class = SensorStateClass.MEASUREMENT
    # The list changes every poll; keep it out of the recorder database.
    _unrecorded_attributes = frozenset({"devices"})

    def __init__(self, coordinator: TeliaCoaxCoordinator) -> None:
        super().__init__(coordinator, "device_list")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data["clients"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        clients = self.coordinator.data["clients"]
        return {
            "devices": clients,
            "wireless_count": _count(self.coordinator.data, "Wi-Fi"),
            "wired_count": _count(self.coordinator.data, "Wire"),
        }


class TeliaCoaxChannelSensor(TeliaCoaxEntity, SensorEntity):
    """Locked cable channels in one direction, with per-channel details."""

    _attr_icon = "mdi:sine-wave"
    _attr_native_unit_of_measurement = "channels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Power/SNR per channel shift every poll; keep them out of the recorder.
    _unrecorded_attributes = frozenset({"channels"})

    def __init__(self, coordinator: TeliaCoaxCoordinator, direction: str) -> None:
        super().__init__(coordinator, f"{direction}_channels")
        self._direction = direction
        self._attr_name = f"{direction.capitalize()} channels"

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data["docsis"].get(f"{self._direction}_locked")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        docsis = self.coordinator.data["docsis"]
        return {
            "total": docsis.get(f"{self._direction}_total"),
            "channels": docsis.get(f"{self._direction}_channels", []),
        }
