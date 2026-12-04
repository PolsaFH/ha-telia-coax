# Telia Coax Router — Home Assistant Integration

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A [Home Assistant](https://www.home-assistant.io/) custom integration for Telia's **cable (coax) routers**: the **Sagemcom F@st 3890 v3** that Get supplied (Get is now part of Telia). For Telia's fiber router, see [ha-telia-f2](https://github.com/PolsaFH/ha-telia-f2).

It talks directly to the router over your LAN (`http://<router-ip>/cgi/json-req`, the same local API the router's web page uses). Nothing goes through Telia's or Sagemcom's servers.

Tested on firmware `FAST3890V3_GET-SIP_sw22.76.19.22p-26`.

## Features

- **Internet**: WAN connected, WAN IPv4/IPv6 address, gateway, connected-since, download/upload speed (Mbit/s) and total data received/sent
- **Cable signal (DOCSIS)**: cable modem status and online sensor, locked downstream/upstream channels (per-channel frequency, modulation, power and SNR as attributes), average downstream and upstream power, lowest downstream SNR, uncorrectable codewords
- **System**: last restart, memory usage, load average, temperature, reboot count
- **Wi-Fi**: one binary sensor per radio (2.4 / 5 GHz) with channel and bandwidth, plus guest Wi-Fi on/off
- **Clients**: wireless and wired client counts, and one *Connected devices* sensor listing every active client with IP, band, Wi-Fi signal (dBm) and device type
- **Presence**: a `device_tracker` per client (home/away), with a 3-minute grace period so phones that sleep their Wi-Fi don't flap

The integration only reads. It never asks the router for the Wi-Fi password or the phone line's SIP credentials.

## Installation

### HACS (recommended)

1. HACS → the three-dot menu (top right) → **Custom repositories**
2. Add this repository URL, category **Integration**
3. Search for "Telia Coax Router" in HACS and install it
4. Restart Home Assistant

### Manual

1. Copy `custom_components/telia_coax` into your Home Assistant `custom_components` folder
2. Restart Home Assistant

## Configuration

Settings → Devices & Services → Add Integration → search for **Telia Coax Router**.

You'll need:
- **Host**: the router's local IP (default `192.168.0.1`)
- **Username** and **password**: the same login you use on the router's web page

The integration logs in and reads a value during setup, so a wrong login or a user without access to the status pages is reported right away. The router is identified by its MAC address, so if its IP changes you can add it again with the new IP and the existing entry is updated.

## How it works

The router's web UI (Sagemcom "XMO" JSON API) logs in with a SHA-512 challenge and then gets a JWT, which the integration uses for every following request, exactly like the browser does. All data is read in a single request every 30 seconds. If the router ends the session, the integration logs in again once. If the router rejects the password, polling stops and Home Assistant asks for the new password, so the router never sees a wrong password repeatedly.

## Trying it without Home Assistant

`scripts/probe.py` uses the integration's API client on its own and prints what it can read (secrets are never printed):

```bash
pip install aiohttp
python scripts/probe.py --host 192.168.0.1 --user <your username>
```

## Development

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest
```

The tests run against a fake router that speaks the same protocol and checks every login hash, JWT and request counter, using data recorded from a real F@st 3890 v3 (anonymised) in `tests/fixtures/router.json`.

## Disclaimer

Not affiliated with Telia, Get or Sagemcom. Use at your own risk.
