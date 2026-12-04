"""Tests for setup, entities, polling and the config flow inside Home Assistant."""
from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.telia_coax.const import DOMAIN

from .conftest import PASSWORD, ROUTER_MAC, USERNAME


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components."""


def _entry(hass, router, password=PASSWORD):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Telia Coax ({router.host})",
        unique_id=ROUTER_MAC,
        data={CONF_HOST: router.host, CONF_USERNAME: USERNAME, CONF_PASSWORD: password},
    )
    entry.add_to_hass(hass)
    return entry


def _reauth_flows(hass):
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == config_entries.SOURCE_REAUTH
    ]


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _state(hass, entity_id):
    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    return state


async def test_setup_creates_entities_from_router_data(hass, router):
    entry = _entry(hass, router)
    await _setup(hass, entry)
    assert entry.state is config_entries.ConfigEntryState.LOADED

    assert _state(hass, "sensor.telia_coax_wan_ip_address").state == "203.0.113.45"
    assert _state(hass, "sensor.telia_coax_cable_modem_status").state == "OPERATIONAL"
    assert _state(hass, "sensor.telia_coax_connected_devices").state == "5"
    assert _state(hass, "sensor.telia_coax_wireless_clients").state == "3"
    assert _state(hass, "sensor.telia_coax_wired_clients").state == "1"
    assert float(_state(hass, "sensor.telia_coax_temperature").state) == 56
    assert float(_state(hass, "sensor.telia_coax_downstream_snr_lowest").state) == 43
    downstream = _state(hass, "sensor.telia_coax_downstream_channels")
    assert downstream.state == "6"
    assert downstream.attributes["total"] == 6
    assert len(downstream.attributes["channels"]) == 6
    # The first poll has no previous reading, so no rate yet.
    assert _state(hass, "sensor.telia_coax_download_speed").state == "unknown"
    assert _state(hass, "sensor.telia_coax_last_restart").state != "unknown"

    assert _state(hass, "binary_sensor.telia_coax_wan_connected").state == "on"
    assert _state(hass, "binary_sensor.telia_coax_cable_modem_online").state == "on"
    assert _state(hass, "binary_sensor.telia_coax_wi_fi_2_4_ghz").state == "on"
    wifi_5 = _state(hass, "binary_sensor.telia_coax_wi_fi_5_ghz")
    assert (wifi_5.state, wifi_5.attributes["channel"]) == ("on", 40)
    assert _state(hass, "binary_sensor.telia_coax_guest_wi_fi").state == "off"

    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    assert device is not None
    assert (device.manufacturer, device.model) == ("Sagemcom", "FAST3890V3")
    assert device.serial_number == "SN0000000000000"
    assert (dr.CONNECTION_NETWORK_MAC, ROUTER_MAC) in device.connections

    assert await hass.config_entries.async_unload(entry.entry_id)
    # Unloading logs out, so reloads don't pile up sessions on the router.
    assert router.logouts == 1
    assert not router.sessions


async def test_never_asks_for_wifi_or_voice_secrets(hass, router):
    entry = _entry(hass, router)
    await _setup(hass, entry)
    assert router.read_paths
    for path in router.read_paths:
        assert path != "Device/WiFi/AccessPoints"
        assert "Security" not in path
        assert "VoiceServices" not in path
        if path.startswith("Device/WiFi/AccessPoints/"):
            assert path.endswith(("/Alias", "/AssociatedDevices"))
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_second_poll_gives_a_rate(hass, router):
    entry = _entry(hass, router)
    await _setup(hass, entry)
    stats = router.values["Device/IP/Interfaces/Interface[Alias='IP_DATA']"]["Stats"]
    stats["BytesReceived"] = str(int(stats["BytesReceived"]) + 50_000_000)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert float(_state(hass, "sensor.telia_coax_download_speed").state) > 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_wrong_password_can_be_replaced(hass, router):
    entry = _entry(hass, router, "wrong")
    await _setup(hass, entry)
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    (flow,) = _reauth_flows(hass)

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: "still wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data[CONF_PASSWORD] == PASSWORD
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unreachable_router_is_retried_without_reauth(hass, router):
    entry = _entry(hass, router)
    await router.stop()
    await _setup(hass, entry)
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    assert not _reauth_flows(hass)


async def test_unexpected_reply_is_not_a_wrong_password(hass, router):
    router.raw_reply = "<html>busy</html>"
    entry = _entry(hass, router)
    await _setup(hass, entry)
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    assert not _reauth_flows(hass)


async def test_user_without_access_is_retried_not_reauthed(hass, router):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ROUTER_MAC,
        data={CONF_HOST: router.host, CONF_USERNAME: "guest", CONF_PASSWORD: ""},
    )
    entry.add_to_hass(hass)
    await _setup(hass, entry)
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    assert not _reauth_flows(hass)


async def test_password_changed_while_running_asks_for_it(hass, router):
    entry = _entry(hass, router)
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    attempts = router.login_attempts

    router.users[USERNAME] = "changed on the router"
    router.expire_sessions()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not coordinator.last_update_success
    assert len(_reauth_flows(hass)) == 1
    assert router.login_attempts == attempts + 1

    # Polling has stopped, so the router doesn't see the old password again.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert router.login_attempts == attempts + 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_rate_limit_while_running_is_retried_without_reauth(hass, router):
    entry = _entry(hass, router)
    await _setup(hass, entry)
    coordinator = entry.runtime_data

    router.rate_limited = True
    router.expire_sessions()
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert not _reauth_flows(hass)

    router.rate_limited = False
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_user_flow(hass, router):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    data = {CONF_HOST: router.host, CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**data, CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == data
    entry = result["result"]
    assert entry.unique_id == ROUTER_MAC  # the router's MAC, not its IP
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}, data=data
    )
    assert result["reason"] == "already_configured"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_user_flow_updates_the_host_of_a_known_router(hass, router):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ROUTER_MAC,
        data={CONF_HOST: "192.0.2.1", CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={CONF_HOST: router.host, CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == router.host


@pytest.mark.parametrize(
    ("change", "login", "error"),
    [
        ({"rate_limited": True}, {}, "too_many_attempts"),
        ({"raw_reply": "<html>busy</html>"}, {}, "unexpected_response"),
        ({"host": "127.0.0.1:1"}, {}, "cannot_connect"),
        ({}, {CONF_PASSWORD: "wrong"}, "invalid_auth"),
        ({}, {CONF_USERNAME: "guest", CONF_PASSWORD: ""}, "no_access"),
    ],
)
async def test_user_flow_errors(hass, router, change, login, error):
    for key, value in change.items():
        setattr(router, key, value)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={
            CONF_HOST: router.host,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            **login,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def test_device_trackers_for_active_clients(hass, router):
    entry = _entry(hass, router)
    await _setup(hass, entry)

    ent_reg = er.async_get(hass)
    tracker_ids = {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if e.domain == "device_tracker"
    }
    # One per active client; inactive hosts in the router's list get none.
    assert set(tracker_ids) == {f"02:00:00:00:00:0{n}" for n in range(1, 6)}
    phone_id = tracker_ids["02:00:00:00:00:01"]
    assert phone_id == "device_tracker.device_1"
    # Unknown MACs are disabled by default, as for every router integration.
    assert ent_reg.async_get(phone_id).disabled_by is not None

    ent_reg.async_update_entity(phone_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    phone = _state(hass, phone_id)
    assert phone.state == "home"
    assert phone.attributes.get("ip") == "192.168.0.18"
    assert await hass.config_entries.async_unload(entry.entry_id)
