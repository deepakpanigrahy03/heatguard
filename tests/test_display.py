"""The colour screen of heatguard show, and its fallback to plain text."""

import builtins
import io

import pytest

from heatguard import display
from heatguard.gpu import GpuSample
from heatguard.profiles import ProfileSensorSource, load_profile

from conftest import GB10_PROFILE, add_spbm_extras, make_sysfs

rich = pytest.importorskip("rich")


def _text(tmp_path, clock=1200.0, spbm=True):
    from rich.console import Console
    thermal, hw = make_sysfs(str(tmp_path))
    if spbm:
        add_spbm_extras(hw)
    profile = load_profile(GB10_PROFILE)
    src = ProfileSensorSource(profile, thermal, hw)
    readings = src.read()
    settings = {"_profile": profile, "stop_c": 92.0, "component_stop_devices": ["nvme"], "clock_throttle_mhz": 1400.0}
    out = io.StringIO()
    Console(file=out, width=160, color_system=None).print(display.screen(
        readings, settings, GpuSample("NVIDIA GB10", 68.0, 50.4, 96.0, 0.0, "fake", clock),
        {"dmi_product": "Acer Veriton GN100"}, "now", src.extras_last, {"zone0": 79.7}))
    return out.getvalue()


def test_colour_screen_content(tmp_path):
    text = _text(tmp_path)
    assert "heatguard show" in text and "15.3 C headroom to the stop level 92.0 C" in text
    assert "PROCHOT 1" in text and "firmware flag" in text and "THROTTLED (below 1400 MHz under load)" in text
    assert "DC input (the power brick)" in text and "peak since start" in text
    assert "● decides (copy)" in text and "■ stops batch at its limit" in text
    assert text.index("zone6") < text.index("spbm.dla")  # ignored sensors last
    assert "65261" not in text


def test_no_power_panel_without_spark_hwmon_and_no_throttle_at_full_clock(tmp_path):
    text = _text(tmp_path, clock=2400.0, spbm=False)
    assert "not available on this machine: the spark_hwmon kernel module" in text  # auto-detected, said plainly
    assert "PROCHOT 1" not in text and "THROTTLED" not in text


def test_heat_colours():
    assert display.heat_style(70.0, 92.0) == display.CALM
    assert display.heat_style(80.0, 92.0) == display.NEAR
    assert display.heat_style(90.0, 92.0).endswith(display.HOT)
    assert display.heat_style(None, 92.0) == "default"


def test_plain_when_not_a_terminal_or_no_color(monkeypatch):
    monkeypatch.setattr("sys.stdout.isatty", lambda: False, raising=False)
    assert display.available() is False
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    assert display.available() is False


def test_plain_when_rich_missing(monkeypatch):
    real = builtins.__import__

    def no_rich(name, *a, **k):
        if name == "rich" or name.startswith("rich."):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setattr(builtins, "__import__", no_rich)
    assert display.available() is False


def test_watchdog_never_imports_the_colour_library():
    import ast
    import os
    here = os.path.join(os.path.dirname(__file__), "..", "python", "heatguard")
    for name in ("watchdog.py", "keeper.py", "workload.py", "rules.py", "sensors.py", "profiles.py"):
        tree = ast.parse(open(os.path.join(here, name)).read())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not any(m and (m.startswith("rich") or m == "heatguard.display") for m in mods), name


def test_compact_folds_copies_and_puts_power_first(tmp_path):
    from rich.console import Console
    thermal, hw = make_sysfs(str(tmp_path))
    add_spbm_extras(hw)
    profile = load_profile(GB10_PROFILE)
    src = ProfileSensorSource(profile, thermal, hw)
    settings = {"_profile": profile, "stop_c": 92.0, "component_stop_devices": ["nvme"]}
    args = (src.read(), settings, None, {}, "now", src.extras_last, None)
    out = io.StringIO()
    console = Console(file=out, width=150, height=40, color_system=None)
    full, compact = display.screen(*args), display.screen(*args, compact=True)
    console.print(compact)
    text = out.getvalue()
    assert "acpitz.temp1" not in text and "2 agree (0.1 C)" in text
    assert text.index("POWER AND STATUS") < text.index("CHIP SENSORS")
    assert "nvme.composite" in text  # components still listed
    assert len(console.render_lines(compact, console.options, pad=False)) < \
        len(console.render_lines(full, console.options, pad=False))
    assert display._short("DC input (the power brick)", 16) == "DC input (the…"
