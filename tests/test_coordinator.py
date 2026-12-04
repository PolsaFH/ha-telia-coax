"""Tests for parsing the router's data and the coordinator's own state."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from custom_components.telia_coax import coordinator as coord_mod
from custom_components.telia_coax.const import CONSIDER_HOME_SECONDS
from custom_components.telia_coax.coordinator import (
    PATH_WAN,
    TeliaCoaxCoordinator,
    ap_clients_path,
    parse_values,
    parse_wan,
)

from .conftest import FIXTURE

AP_ALIASES = ["PRIV0", "VID1", "GUEST1", "GUEST3", "VID1_BH"]


def _parse(values=FIXTURE):
    associated = {alias: values.get(ap_clients_path(alias)) for alias in AP_ALIASES}
    return parse_values(values, associated)


def _bare() -> TeliaCoaxCoordinator:
    c = object.__new__(TeliaCoaxCoordinator)
    c._seen = {}
    c._stamps = {}
    c._prev_wan = None
    c.data = {}
    return c


def test_info():
    info = _parse()["info"]
    assert info["product_class"] == "FAST3890V3"
    assert info["mac"] == "02:00:00:00:00:FF"
    assert info["sw_version"] == "FAST3890V3_GET-SIP_sw22.76.19.22p-26"


def test_system():
    system = _parse()["system"]
    assert system["uptime"] == 1958216
    assert system["reboot_count"] == 39
    # Used = total - available (cache counts as available).
    assert system["memory_used"] == round((296828 - 95884) * 100 / 296828, 1)
    assert system["load_1m"] == 0.035156
    assert system["temperature"] == 56


def test_wan():
    wan = _parse()["wan"]
    assert wan == {
        "status": "UP",
        "connected": True,
        "ipv4": "203.0.113.45",
        "gateway": "203.0.113.1",
        "dns": ["198.51.100.1", "198.51.100.2"],
        "ipv6": "2001:db8:0:4::45",  # the GUA, not the link-local address
        "status_seconds": 1956541,
        "rx_bytes": 4644764612,  # sent by the router as strings
        "tx_bytes": 1512199890,
    }


def test_wan_down_is_not_connected():
    iface = copy.deepcopy(FIXTURE[PATH_WAN])
    iface["Status"] = "LOWERLAYERDOWN"
    assert parse_wan(iface)["connected"] is False


def test_docsis():
    docsis = _parse()["docsis"]
    assert docsis["status"] == "OPERATIONAL"
    assert docsis["operational"] is True
    assert (docsis["downstream_locked"], docsis["downstream_total"]) == (6, 6)
    assert (docsis["upstream_locked"], docsis["upstream_total"]) == (4, 4)
    assert docsis["downstream_snr_min"] == 43
    assert docsis["downstream_power_avg"] == round((3.8 + 5.1 + 5 + 5 + 4.9 + 4.2) / 6, 1)
    assert docsis["upstream_power_avg"] == round((44 + 43 + 42 + 41.5) / 4, 1)
    assert docsis["uncorrectable_codewords"] == 21
    ofdm = docsis["downstream_channels"][-1]  # the DOCSIS 3.1 channel
    assert ofdm["frequency_mhz"] == 825.0
    assert ofdm["snr_db"] == 43


def test_clients():
    clients = {c["mac"]: c for c in _parse()["clients"]}
    assert set(clients) == {f"02:00:00:00:00:0{n}" for n in range(1, 6)}

    phone = clients["02:00:00:00:00:01"]
    assert phone == {
        "mac": "02:00:00:00:00:01",
        "hostname": "Device 1",
        "ip": "192.168.0.18",
        "link_type": "Wi-Fi",
        "band": "5 GHz",
        "rssi": -53,
        "access_point": "VID1",
        "device_type": "Smartphone",
    }
    # Listed inactive on PRIV0 and active on VID1: the active entry wins.
    assert clients["02:00:00:00:00:03"]["rssi"] == -49
    wired = clients["02:00:00:00:00:04"]
    assert (wired["link_type"], wired["band"], wired["rssi"]) == ("Wire", None, None)
    other = clients["02:00:00:00:00:05"]
    assert (other["link_type"], other["hostname"]) == ("Other", None)


def test_radios_and_ssids():
    data = _parse()
    assert [(r["alias"], r["band"], r["up"]) for r in data["radios"]] == [
        ("RADIO2G4", "2.4 GHz", True),
        ("RADIO5G", "5 GHz", True),
    ]
    guests = [s for s in data["ssids"] if s["guest"]]
    assert [s["alias"] for s in guests] == ["WL_GUEST", "WL_GUEST_5G"]
    assert not any(s["up"] for s in guests)


def test_missing_data_reads_as_unknown():
    data = parse_values({})
    assert data["wan"] == {"connected": None}
    assert data["docsis"]["operational"] is None
    assert data["docsis"]["downstream_locked"] is None
    assert data["docsis"]["uncorrectable_codewords"] is None
    assert data["system"]["memory_used"] is None
    assert data["clients"] == data["radios"] == data["ssids"] == []


def test_throughput_rate_and_counter_reset(monkeypatch):
    now = {"t": 100.0}
    monkeypatch.setattr(coord_mod.time, "monotonic", lambda: now["t"])
    c = _bare()
    assert c._throughput(1_000, 500) == {"rx_mbps": None, "tx_mbps": None}
    now["t"] = 110.0
    assert c._throughput(1_000 + 12_500_000, 500 + 1_250_000) == {
        "rx_mbps": 10.0,
        "tx_mbps": 1.0,
    }
    now["t"] = 120.0
    # A reboot resets the counters: no rate, rather than a huge spike.
    assert c._throughput(10, 10) == {"rx_mbps": None, "tx_mbps": None}
    assert c._throughput(None, None) == {"rx_mbps": None, "tx_mbps": None}


def test_since_timestamp_does_not_jitter(monkeypatch):
    start = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
    now = {"t": start}
    monkeypatch.setattr(coord_mod.dt_util, "utcnow", lambda: now["t"])
    c = _bare()

    first = c._since("boot", 1000)
    assert first == start - timedelta(seconds=1000)
    # 30 s later the router reports 1031 s (a second of jitter): unchanged.
    now["t"] = start + timedelta(seconds=30)
    assert c._since("boot", 1031) == first
    # A real restart moves it.
    assert c._since("boot", 5) == start + timedelta(seconds=25)
    assert c._since("boot", None) is None


def test_consider_home_window(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(coord_mod.time, "monotonic", lambda: now["t"])
    c = _bare()
    c._seen["aa"] = 1000.0
    assert c.is_home("aa")
    now["t"] = 1000.0 + CONSIDER_HOME_SECONDS - 1
    assert c.is_home("aa")
    now["t"] = 1000.0 + CONSIDER_HOME_SECONDS + 1
    assert not c.is_home("aa")
    assert not c.is_home("never-seen")
