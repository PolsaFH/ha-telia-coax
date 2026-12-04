"""Coordinator that polls the router and normalizes its TR-181 data.

Everything is read in one XMO request per poll (see api.py). The xpaths
below were confirmed against a Sagemcom F@st 3890 v3 on Telia/Get firmware
FAST3890V3_GET-SIP_sw22.76.19.22p-26.

The integration only reads. It deliberately never reads a whole
Device/WiFi/AccessPoints entry or Device/Services/VoiceServices, because
those carry the Wi-Fi password and SIP credentials. Wi-Fi client details
come from each access point's AssociatedDevices list instead.

The parse_* functions are pure, so they can be tested on recorded data.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import TeliaCoaxApiError, TeliaCoaxAuthError, TeliaCoaxClient
from .const import (
    CONSIDER_HOME_SECONDS,
    DOMAIN,
    MAX_ACCESS_POINTS,
    TIMESTAMP_TOLERANCE_SECONDS,
    UPDATE_INTERVAL_SECONDS,
    WAN_INTERFACE_ALIAS,
)

_LOGGER = logging.getLogger(__name__)

type TeliaCoaxConfigEntry = ConfigEntry[TeliaCoaxCoordinator]

INFO_PATHS: dict[str, str] = {
    "model": "Device/DeviceInfo/ModelName",
    "product_class": "Device/DeviceInfo/ProductClass",
    "manufacturer": "Device/DeviceInfo/Manufacturer",
    "sw_version": "Device/DeviceInfo/SoftwareVersion",
    "hw_version": "Device/DeviceInfo/HardwareVersion",
    "serial_number": "Device/DeviceInfo/SerialNumber",
    "mac": "Device/DeviceInfo/MACAddress",
    "router_name": "Device/DeviceInfo/RouterName",
}
PATH_MAC = INFO_PATHS["mac"]
PATH_UPTIME = "Device/DeviceInfo/UpTime"
PATH_REBOOT_COUNT = "Device/DeviceInfo/RebootCount"
PATH_MEMORY = "Device/DeviceInfo/MemoryStatus"
PATH_LOAD = "Device/DeviceInfo/ProcessStatus/LoadAverage"
PATH_TEMPERATURE = "Device/DeviceInfo/TemperatureStatus/TemperatureSensors"
PATH_WAN = f"Device/IP/Interfaces/Interface[Alias='{WAN_INTERFACE_ALIAS}']"
PATH_CM_STATUS = "Device/Docsis/CableModem/Status"
PATH_DOWNSTREAMS = "Device/Docsis/CableModem/Downstreams"
PATH_UPSTREAMS = "Device/Docsis/CableModem/Upstreams"
PATH_HOSTS = "Device/Hosts/Hosts"
PATH_RADIOS = "Device/WiFi/Radios"
PATH_SSIDS = "Device/WiFi/SSIDs"

POLL_PATHS: tuple[str, ...] = (
    *INFO_PATHS.values(),
    PATH_UPTIME,
    PATH_REBOOT_COUNT,
    PATH_MEMORY,
    PATH_LOAD,
    PATH_TEMPERATURE,
    PATH_WAN,
    PATH_CM_STATUS,
    PATH_DOWNSTREAMS,
    PATH_UPSTREAMS,
    PATH_HOSTS,
    PATH_RADIOS,
    PATH_SSIDS,
)

BAND_LABELS = {"2_4GHZ": "2.4 GHz", "5GHZ": "5 GHz", "6GHZ": "6 GHz"}
_RADIO_REF = re.compile(r"Radio\[([^\]]+)\]")


def ap_alias_path(uid: int) -> str:
    return f"Device/WiFi/AccessPoints/AccessPoint[@uid={uid}]/Alias"


def ap_clients_path(alias: str) -> str:
    return f"Device/WiFi/AccessPoints/AccessPoint[Alias='{alias}']/AssociatedDevices"


class TeliaCoaxCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls the router and turns its answer into one data dict."""

    config_entry: TeliaCoaxConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: TeliaCoaxConfigEntry, client: TeliaCoaxClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )
        self.client = client
        # Aliases of the Wi-Fi access points, found once (None = not yet).
        self._ap_aliases: list[str] | None = None
        # Previous WAN byte counters as (monotonic time, rx, tx).
        self._prev_wan: tuple[float, int, int] | None = None
        # mac -> monotonic time the router last listed it as active.
        self._seen: dict[str, float] = {}
        # key -> last published "since" timestamp, to keep it steady.
        self._stamps: dict[str, datetime] = {}

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if self._ap_aliases is None:
                self._ap_aliases = await self._discover_access_points()
            paths = [*POLL_PATHS, *(ap_clients_path(a) for a in self._ap_aliases)]
            values = await self.client.async_get_values(paths)
        except TeliaCoaxAuthError as err:
            # Stops polling and asks for the password right away: repeating
            # a rejected login could make the router block further logins.
            raise ConfigEntryAuthFailed(str(err)) from err
        except TeliaCoaxApiError as err:
            raise UpdateFailed(f"Could not read the router: {err}") from err

        if PATH_UPTIME not in values:
            raise UpdateFailed(
                "The router returned no system data. Does this user have "
                "access to the router's status pages?"
            )

        associated = {
            alias: values.get(ap_clients_path(alias)) for alias in self._ap_aliases
        }
        data = parse_values(values, associated)

        system = data["system"]
        system["boot_time"] = self._since("boot", system.get("uptime"))
        wan = data["wan"]
        wan["connected_since"] = self._since(
            "wan", wan.get("status_seconds") if wan.get("connected") else None
        )
        wan.update(self._throughput(wan.get("rx_bytes"), wan.get("tx_bytes")))

        now = time.monotonic()
        for client in data["clients"]:
            self._seen[client["mac"]] = now
        return data

    async def _discover_access_points(self) -> list[str]:
        """Find the access point aliases by probing uid 1..MAX_ACCESS_POINTS."""
        paths = [ap_alias_path(uid) for uid in range(1, MAX_ACCESS_POINTS + 1)]
        values = await self.client.async_get_values(paths)
        aliases = [
            values[path]
            for path in paths
            if isinstance(values.get(path), str) and values[path]
        ]
        _LOGGER.debug("Wi-Fi access points: %s", aliases)
        return aliases

    def _since(self, key: str, seconds: Any) -> datetime | None:
        """Turn "N seconds ago" into a timestamp that does not jitter."""
        if not isinstance(seconds, int) or seconds < 0:
            self._stamps.pop(key, None)
            return None
        stamp = (dt_util.utcnow() - timedelta(seconds=seconds)).replace(microsecond=0)
        previous = self._stamps.get(key)
        if (
            previous is not None
            and abs((stamp - previous).total_seconds()) <= TIMESTAMP_TOLERANCE_SECONDS
        ):
            return previous
        self._stamps[key] = stamp
        return stamp

    def _throughput(self, rx: int | None, tx: int | None) -> dict[str, float | None]:
        """Turn the WAN byte counters into a live rate in Mbit/s."""
        if rx is None or tx is None:
            self._prev_wan = None
            return {"rx_mbps": None, "tx_mbps": None}
        now = time.monotonic()
        rx_mbps = tx_mbps = None
        if self._prev_wan is not None:
            prev_t, prev_rx, prev_tx = self._prev_wan
            dt = now - prev_t
            # A reboot resets the counters; that must not read as a spike.
            if dt > 0 and rx >= prev_rx and tx >= prev_tx:
                rx_mbps = round((rx - prev_rx) * 8 / dt / 1_000_000, 3)
                tx_mbps = round((tx - prev_tx) * 8 / dt / 1_000_000, 3)
        self._prev_wan = (now, rx, tx)
        return {"rx_mbps": rx_mbps, "tx_mbps": tx_mbps}

    def seen_macs(self) -> list[str]:
        """Every client MAC seen active since startup (one tracker each)."""
        return list(self._seen)

    def is_home(self, mac: str) -> bool:
        """Whether a MAC was active recently enough to count as home."""
        last_seen = self._seen.get(mac)
        if last_seen is None:
            return False
        return (time.monotonic() - last_seen) <= CONSIDER_HOME_SECONDS

    def client_record(self, mac: str) -> dict[str, Any] | None:
        """The current client entry for a MAC, if it is active right now."""
        for client in (self.data or {}).get("clients", []):
            if client.get("mac") == mac:
                return client
        return None


# --- Pure parsing ---------------------------------------------------------


def parse_values(
    values: Mapping[str, Any], associated: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Turn {xpath: value} from the router into the integration's data."""
    radios = parse_radios(values.get(PATH_RADIOS))
    return {
        "info": {key: _str(values.get(path)) for key, path in INFO_PATHS.items()},
        "system": parse_system(values),
        "wan": parse_wan(values.get(PATH_WAN)),
        "docsis": parse_docsis(
            values.get(PATH_CM_STATUS),
            values.get(PATH_DOWNSTREAMS),
            values.get(PATH_UPSTREAMS),
        ),
        "radios": radios,
        "ssids": parse_ssids(values.get(PATH_SSIDS)),
        "clients": parse_clients(values.get(PATH_HOSTS), radios, associated or {}),
    }


def parse_system(values: Mapping[str, Any]) -> dict[str, Any]:
    memory = _mapping(values.get(PATH_MEMORY))
    total = _int(memory.get("Total"))
    available = _int(memory.get("Available"))
    if total and available is not None:
        memory_used = round((total - available) * 100 / total, 1)
    else:
        free_pct = _int(memory.get("FreeMemoryPercentage"))
        memory_used = 100 - free_pct if free_pct is not None else None

    load = _mapping(values.get(PATH_LOAD))
    return {
        "uptime": _int(values.get(PATH_UPTIME)),
        "reboot_count": _int(values.get(PATH_REBOOT_COUNT)),
        "memory_used": memory_used,
        "memory_total_kb": total,
        "memory_available_kb": available,
        "load_1m": _float(load.get("Load1")),
        "load_5m": _float(load.get("Load5")),
        "load_15m": _float(load.get("Load15")),
        "temperature": _main_temperature(values.get(PATH_TEMPERATURE)),
    }


def _main_temperature(sensors: Any) -> float | None:
    """The SoC temperature. The other sensors read a fixed 25 on this unit."""
    if not isinstance(sensors, list):
        return None
    entries = [s for s in sensors if isinstance(s, Mapping)]
    for sensor in entries:
        if sensor.get("Alias") == "mainSensor":
            return _float(sensor.get("Value"))
    return _float(entries[0].get("Value")) if entries else None


def parse_wan(iface: Any) -> dict[str, Any]:
    iface = _mapping(iface)
    if not iface:
        return {"connected": None}
    status = _str(iface.get("Status"))

    ipv4 = gateway = None
    dns: list[str] = []
    for addr in iface.get("IPv4Addresses") or []:
        if not isinstance(addr, Mapping) or not addr.get("Enable"):
            continue
        ip = _str(addr.get("IPAddress"))
        if ip and ip != "0.0.0.0":
            ipv4 = ip
            gateway = _str(addr.get("IPGateway"))
            dns = [d.strip() for d in (addr.get("Dns") or "").split(",") if d.strip()]
            break

    ipv6 = None
    for addr in iface.get("IPv6Addresses") or []:
        if (
            isinstance(addr, Mapping)
            and addr.get("Enable")
            and addr.get("IPv6Type") == "GUA"
            and _str(addr.get("IPAddress"))
        ):
            ipv6 = addr["IPAddress"]
            break

    stats = _mapping(iface.get("Stats"))
    return {
        "status": status,
        "connected": status == "UP" and ipv4 is not None,
        "ipv4": ipv4,
        "gateway": gateway,
        "dns": dns,
        "ipv6": ipv6,
        # TR-181 LastChange: seconds since the interface entered its status.
        "status_seconds": _int(iface.get("LastChange")),
        # BytesReceived on the WAN side is what came in from the internet.
        "rx_bytes": _int(stats.get("BytesReceived")),
        "tx_bytes": _int(stats.get("BytesSent")),
    }


def parse_docsis(status: Any, downstreams: Any, upstreams: Any) -> dict[str, Any]:
    status = _str(status)
    ds = _channels(downstreams)
    us = _channels(upstreams)
    ds_locked = [c for c in ds or [] if c.get("LockStatus")]
    us_locked = [c for c in us or [] if c.get("LockStatus")]
    ds_power = _numbers(ds_locked, "PowerLevel")
    ds_snr = _numbers(ds_locked, "SNR")
    us_power = _numbers(us_locked, "PowerLevel")
    uncorrectable = _numbers(ds or [], "UncorrectableCodewords")
    return {
        "status": status,
        "operational": status == "OPERATIONAL" if status else None,
        "downstream_locked": len(ds_locked) if ds is not None else None,
        "downstream_total": len(ds) if ds is not None else None,
        "upstream_locked": len(us_locked) if us is not None else None,
        "upstream_total": len(us) if us is not None else None,
        "downstream_power_avg": _avg(ds_power),
        "downstream_power_min": min(ds_power) if ds_power else None,
        "downstream_power_max": max(ds_power) if ds_power else None,
        "downstream_snr_avg": _avg(ds_snr),
        "downstream_snr_min": min(ds_snr) if ds_snr else None,
        "upstream_power_avg": _avg(us_power),
        "upstream_power_max": max(us_power) if us_power else None,
        "uncorrectable_codewords": int(sum(uncorrectable)) if ds else None,
        "downstream_channels": [_channel_summary(c, "SNR") for c in ds or []],
        "upstream_channels": [_channel_summary(c) for c in us or []],
    }


def _channel_summary(channel: Mapping[str, Any], snr_key: str | None = None) -> dict[str, Any]:
    frequency = _float(channel.get("Frequency"))
    summary = {
        "channel_id": channel.get("ChannelID"),
        "locked": bool(channel.get("LockStatus")),
        "frequency_mhz": round(frequency / 1_000_000, 2) if frequency else None,
        "modulation": channel.get("Modulation"),
        "power_dbmv": _float(channel.get("PowerLevel")),
    }
    if snr_key:
        summary["snr_db"] = _float(channel.get(snr_key))
    return summary


def parse_radios(radios: Any) -> list[dict[str, Any]]:
    result = []
    for radio in radios if isinstance(radios, list) else []:
        if not isinstance(radio, Mapping) or not _str(radio.get("Alias")):
            continue
        raw_band = _str(radio.get("OperatingFrequencyBand"))
        result.append(
            {
                "alias": radio["Alias"],
                "band": BAND_LABELS.get(raw_band or "", raw_band),
                "enabled": bool(radio.get("Enable")),
                "up": radio.get("Status") == "UP",
                "status": _str(radio.get("Status")),
                "channel": radio.get("Channel"),
                "bandwidth": _str(radio.get("OperatingChannelBandwidth")),
                "standards": _str(radio.get("OperatingStandards")),
            }
        )
    return result


def parse_ssids(ssids: Any) -> list[dict[str, Any]]:
    result = []
    for ssid in ssids if isinstance(ssids, list) else []:
        if not isinstance(ssid, Mapping) or not _str(ssid.get("Alias")):
            continue
        result.append(
            {
                "alias": ssid["Alias"],
                "ssid": _str(ssid.get("SSID")),
                "enabled": bool(ssid.get("Enable")),
                "up": ssid.get("Status") == "UP",
                "guest": "GUEST" in ssid["Alias"].upper(),
            }
        )
    return result


def parse_clients(
    hosts: Any, radios: list[dict[str, Any]], associated: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Active hosts, with Wi-Fi band and signal where the router has them."""
    band_by_radio = {r["alias"]: r["band"] for r in radios}

    wifi: dict[str, dict[str, Any]] = {}
    for ap_alias, devices in associated.items():
        for device in devices if isinstance(devices, list) else []:
            if not isinstance(device, Mapping) or not device.get("Active"):
                continue
            mac = _mac(device.get("MACAddress"))
            if mac:
                wifi[mac] = {
                    "access_point": ap_alias,
                    "rssi": _int(device.get("SignalStrength")),
                    "standard": _str(device.get("OperatingStandard")),
                }

    clients = []
    for host in hosts if isinstance(hosts, list) else []:
        if not isinstance(host, Mapping) or host.get("Active") is not True:
            continue
        mac = _mac(host.get("PhysAddress"))
        if not mac:
            continue
        interface = host.get("InterfaceType")
        link_type = {"WiFi": "Wi-Fi", "Ethernet": "Wire"}.get(interface, "Other")
        match = _RADIO_REF.search(host.get("Layer1Interface") or "")
        details = wifi.get(mac, {})
        clients.append(
            {
                "mac": mac,
                "hostname": _str(host.get("UserFriendlyName"))
                or _str(host.get("UserHostName"))
                or _str(host.get("HostName")),
                "ip": _str(host.get("IPAddress")) or _first_active_ipv4(host),
                "link_type": link_type,
                "band": band_by_radio.get(match.group(1)) if match else None,
                "rssi": details.get("rssi"),
                "access_point": details.get("access_point"),
                "device_type": _str(host.get("DetectedDeviceType")),
            }
        )
    return clients


def _first_active_ipv4(host: Mapping[str, Any]) -> str | None:
    for addr in host.get("IPv4Addresses") or []:
        if isinstance(addr, Mapping) and addr.get("Active") and _str(addr.get("IPAddress")):
            return addr["IPAddress"]
    return None


# --- Small coercion helpers ----------------------------------------------


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _channels(value: Any) -> list[Mapping[str, Any]] | None:
    if not isinstance(value, list):
        return None
    return [c for c in value if isinstance(c, Mapping)]


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int(value: Any) -> int | None:
    """Ints, and the large counters the router sends as strings."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _numbers(channels: list[Mapping[str, Any]], key: str) -> list[float]:
    return [n for n in (_float(c.get(key)) for c in channels) if n is not None]


def _avg(numbers: list[float]) -> float | None:
    return round(sum(numbers) / len(numbers), 1) if numbers else None


def _mac(value: Any) -> str | None:
    return value.lower() if isinstance(value, str) and value else None
