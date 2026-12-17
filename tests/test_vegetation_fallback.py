"""Unit tests ensuring optional vegetation failure never aborts the audit or fabricates counts."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from osmnx._errors import ResponseStatusCodeError

from shaderoute.data import _load_vegetation


def _load_audit_module():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "01_check_data.py"
    spec = importlib.util.spec_from_file_location("check_data_script", script_path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_load_vegetation_handles_http_502_without_retrying():
    calls = 0

    def fake_features_from_polygon(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise ResponseStatusCodeError("'overpass-api.de' responded: 502 Bad Gateway")

    fake_ox = SimpleNamespace(features_from_polygon=fake_features_from_polygon)
    veg, status = _load_vegetation(fake_ox, routing_ll=None, crs="EPSG:32643", allow_network=True)

    assert calls == 1  # No automatic retry
    assert veg is None
    assert status["status"] == "unavailable"
    assert "502" in status["reason"]


def test_vegetation_audit_does_not_invent_counts_when_unavailable():
    mod = _load_audit_module()
    result = mod.vegetation_audit(
        veg=None,
        routing_boundary=None,
        veg_status={"status": "unavailable", "reason": "HTTP 502 Bad Gateway"},
    )
    assert result["status"] == "unavailable"
    assert result["counts"] is None
    assert "502" in result["reason"]
