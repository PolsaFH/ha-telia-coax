"""The Telia coax router integration (Sagemcom F@st 3890 v3)."""
from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import TeliaCoaxClient
from .const import REQUEST_TIMEOUT_SECONDS
from .coordinator import TeliaCoaxConfigEntry, TeliaCoaxCoordinator

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.DEVICE_TRACKER,
    Platform.SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: TeliaCoaxConfigEntry) -> bool:
    client = TeliaCoaxClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    coordinator = TeliaCoaxCoordinator(hass, entry, client)
    try:
        # A wrong password raises ConfigEntryAuthFailed here (reauth); an
        # unreachable router raises ConfigEntryNotReady (retried).
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        await client.async_close()
        raise

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TeliaCoaxConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        # Log out, so reloads don't pile up sessions on the router.
        await entry.runtime_data.client.async_close()
    return unload_ok
