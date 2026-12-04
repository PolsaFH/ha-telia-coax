"""Config flow for the Telia coax router integration."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac

from .api import (
    TeliaCoaxApiError,
    TeliaCoaxAuthError,
    TeliaCoaxClient,
    TeliaCoaxConnectionError,
    TeliaCoaxRateLimitError,
)
from .const import DEFAULT_HOST, DOMAIN, REQUEST_TIMEOUT_SECONDS
from .coordinator import PATH_MAC, PATH_UPTIME

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class TeliaCoaxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a Telia coax router."""

    VERSION = 1

    async def _async_try_login(
        self, data: Mapping[str, Any]
    ) -> tuple[dict[str, str], str | None]:
        """Log in and read a value. Returns (form errors, router MAC)."""
        client = TeliaCoaxClient(
            async_get_clientsession(self.hass),
            data[CONF_HOST],
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        try:
            values = await client.async_get_values([PATH_MAC, PATH_UPTIME])
        except TeliaCoaxAuthError:
            return {"base": "invalid_auth"}, None
        except TeliaCoaxRateLimitError:
            return {"base": "too_many_attempts"}, None
        except TeliaCoaxConnectionError as err:
            _LOGGER.debug("Could not connect to the router: %s", err)
            return {"base": "cannot_connect"}, None
        except TeliaCoaxApiError as err:
            _LOGGER.warning("Unexpected answer from the router: %s", err)
            return {"base": "unexpected_response"}, None
        except Exception:
            _LOGGER.exception("Unexpected error while logging in to the router")
            return {"base": "unknown"}, None
        finally:
            await client.async_close()

        if PATH_UPTIME not in values:
            # Logged in, but this user may not read the status data.
            return {"base": "no_access"}, None
        mac = values.get(PATH_MAC)
        return {}, format_mac(mac) if isinstance(mac, str) and mac else None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            errors, mac = await self._async_try_login(user_input)
            if not errors:
                # The router's MAC survives an IP change; the host is a fallback.
                await self.async_set_unique_id(mac or user_input[CONF_HOST])
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST]}
                )
                return self.async_create_entry(
                    title=f"Telia Coax ({user_input[CONF_HOST]})",
                    data=user_input,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                {k: v for k, v in (user_input or {}).items() if k != CONF_PASSWORD},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start when the router rejects the stored username or password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the username and password again."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()

        if user_input is not None:
            errors, _mac = await self._async_try_login({**entry.data, **user_input})
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        username = (user_input or entry.data)[CONF_USERNAME]
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=username): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            description_placeholders={"host": entry.data[CONF_HOST]},
            errors=errors,
        )
