#!/usr/bin/env python3
"""Log in to a Telia coax router and print what the integration would read.

Uses the integration's own API client, without Home Assistant. Secrets
(Wi-Fi keys, passwords, tokens) are never printed.

    python scripts/probe.py --host 192.168.0.1 --user admin

The password is asked for interactively. To script it, set TELIA_PASSWORD
in the environment instead (an empty value means an empty password).
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import os
import re
import sys
from pathlib import Path
from typing import Any

import aiohttp

API_FILE = Path(__file__).resolve().parent.parent / "custom_components/telia_coax/api.py"
_spec = importlib.util.spec_from_file_location("telia_coax_api", API_FILE)
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)

SECRET = re.compile(r"pass|psk|secret|token|keyphrase|wepkey|presharedkey|credential", re.I)

# The same xpaths the integration polls (coordinator.POLL_PATHS; a test keeps
# the two lists equal). Wi-Fi clients are read per access point, as there.
PATHS = [
    "Device/DeviceInfo/ModelName",
    "Device/DeviceInfo/ProductClass",
    "Device/DeviceInfo/Manufacturer",
    "Device/DeviceInfo/SoftwareVersion",
    "Device/DeviceInfo/HardwareVersion",
    "Device/DeviceInfo/SerialNumber",
    "Device/DeviceInfo/MACAddress",
    "Device/DeviceInfo/RouterName",
    "Device/DeviceInfo/UpTime",
    "Device/DeviceInfo/RebootCount",
    "Device/DeviceInfo/MemoryStatus",
    "Device/DeviceInfo/ProcessStatus/LoadAverage",
    "Device/DeviceInfo/TemperatureStatus/TemperatureSensors",
    "Device/IP/Interfaces/Interface[Alias='IP_DATA']",
    "Device/Docsis/CableModem/Status",
    "Device/Docsis/CableModem/Downstreams",
    "Device/Docsis/CableModem/Upstreams",
    "Device/Hosts/Hosts",
    "Device/WiFi/Radios",
    "Device/WiFi/SSIDs",
]
MAX_ACCESS_POINTS = 16


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "<redacted>" if SECRET.search(k) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def summary(value: Any) -> str:
    if isinstance(value, list):
        return f"list of {len(value)}"
    if isinstance(value, dict):
        keys = ", ".join(list(value)[:8])
        return f"object {{{keys}{', ...' if len(value) > 8 else ''}}}"
    return repr(value)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="192.168.0.1")
    parser.add_argument("--user", required=True)
    parser.add_argument("--path", action="append", help="read these xpaths instead")
    args = parser.parse_args()

    password = os.environ.get("TELIA_PASSWORD")
    if password is None:
        password = getpass.getpass(f"Password for {args.user}@{args.host}: ")

    async with aiohttp.ClientSession() as session:
        client = api.TeliaCoaxClient(session, args.host, args.user, password)
        try:
            await client.async_login()
            print(f"Login OK as {args.user!r} ({'JWT' if client._token else 'hash'} auth)")
            paths = list(args.path or PATHS)
            if not args.path:
                alias_paths = [
                    f"Device/WiFi/AccessPoints/AccessPoint[@uid={uid}]/Alias"
                    for uid in range(1, MAX_ACCESS_POINTS + 1)
                ]
                found = await client.async_get_values(alias_paths)
                aliases = [found[p] for p in alias_paths if found.get(p)]
                print(f"  Wi-Fi access points: {', '.join(aliases) or 'none found'}")
                paths += [
                    f"Device/WiFi/AccessPoints/AccessPoint[Alias='{a}']/AssociatedDevices"
                    for a in aliases
                ]
            values = await client.async_get_values(paths)
            for path in paths:
                if path in values:
                    print(f"  OK  {path}: {summary(redact(values[path]))}")
                else:
                    print(f"  --  {path}: no value (missing or not allowed)")
        except api.TeliaCoaxAuthError as err:
            print(f"Login rejected: {err}")
            return 1
        except api.TeliaCoaxApiError as err:
            print(f"Failed: {type(err).__name__}: {err}")
            return 1
        finally:
            await client.async_close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
