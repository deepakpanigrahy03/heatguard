"""Sensor interface, file source, and the adapter against a stand-in for the host reader."""

import os
import sys
import textwrap

import pytest

from heatguard.idle import PlaceholderIdleVerifier
from heatguard.sensors import FAILED, FRESH, INVALID, FakeSensorSource, FileSensorSource, load_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_hottest_ignores_non_fresh():
    src = FakeSensorSource({"sensors": ["a"], "temp_c": 60.0})
    src.read()
    assert src.hottest().temp_c == 60.0
    src.quality = FAILED
    src.read()
    assert src.hottest() is None


def test_file_source(tmp_path):
    path = tmp_path / "t"
    src = FileSensorSource({"path": str(path), "sensor": "t"})
    assert src.read()[0].quality == FAILED
    path.write_text("44.5\n")
    assert src.read()[0].temp_c == 44.5 and src.hottest().temp_c == 44.5
    path.write_text("hot")
    assert src.read()[0].quality == INVALID


def test_placeholder_never_verifies():
    idle = PlaceholderIdleVerifier(5.0)
    idle.start(0.0)
    assert idle.poll(4.9) is None
    result = idle.poll(5.0)
    assert result.verified is False and result.note == "idle not verified"


def test_adapter_maps_host_reader(tmp_path):
    """A stand-in for core.safety.sensor_limit with the interface seen on the machine."""
    pytest.importorskip("yaml")  # the adapter reads the A-LEMS YAML settings
    pkg = tmp_path / "core" / "safety"
    pkg.mkdir(parents=True)
    (tmp_path / "core" / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("")
    (pkg / "sensor_limit.py").write_text(textwrap.dedent("""
        def load_sensor_limit(block):
            return dict(block)
        class SensorLimitSource(object):
            def __init__(self, sl, **kw):
                self.cfg = sl
            def _sensors(self):
                return [("zone:0:acpitz", 61.5, {"raw": 61500, "unit": "millicelsius"}),
                        ("hwmon:spbm:dla", -0.3, {"raw": 27290, "unit": "decikelvin"}),
                        ("zone:5:acpitz", None, {"raw": None, "unit": "millicelsius"})]
    """))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "app.yaml").write_text(
        "safety:\n  thermal:\n    sensor_limit:\n      valid_min_c: 1.0\n      valid_max_c: 150.0\n")
    for name in list(sys.modules):
        if name == "core" or name.startswith("core."):
            del sys.modules[name]
    src = load_source("alems_sensor_limit:AlemsSensorLimitSource",
                      {"repo_root": str(tmp_path), "settings_file": "config/app.yaml"},
                      os.path.join(ROOT, "integrations"))
    readings = {r.sensor: r for r in src.read()}
    assert readings["zone:0:acpitz"].quality == FRESH and readings["zone:0:acpitz"].temp_c == 61.5
    assert readings["hwmon:spbm:dla"].quality == INVALID
    assert readings["zone:5:acpitz"].quality == FAILED
    assert src.hottest().sensor == "zone:0:acpitz"
    sys.path.remove(str(tmp_path))
    for name in list(sys.modules):
        if name == "core" or name.startswith("core."):
            del sys.modules[name]
