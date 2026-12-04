"""The probe script must read exactly what the integration polls."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from custom_components.telia_coax.const import MAX_ACCESS_POINTS
from custom_components.telia_coax.coordinator import POLL_PATHS

PROBE = Path(__file__).resolve().parent.parent / "scripts" / "probe.py"


def test_probe_paths_match_the_integration():
    spec = importlib.util.spec_from_file_location("probe", PROBE)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    assert probe.PATHS == list(POLL_PATHS)
    assert probe.MAX_ACCESS_POINTS == MAX_ACCESS_POINTS
