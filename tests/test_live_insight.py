"""Live view (phase 2): near-stop warning, watch-only power forecast, live.json, estimate."""

import json
import os
from types import SimpleNamespace

import pytest

from heatguard import api
from heatguard.insight import Insight
from heatguard.settings import SettingsError, _check_forecast

FORECAST = {"a_c": 40.0, "r_gpu_c_per_w": 0.6, "r_cpu_c_per_w": 1.8, "tau_s": 30.0, "horizon_s": 20.0,
            "cpu_energy_counter": "cpu_p"}


class Events(object):
    def __init__(self):
        self.items = []

    def emit(self, kind, **fields):
        self.items.append(dict(fields, event=kind))

    def kinds(self):
        return [e["event"] for e in self.items]


def hot(c):
    return SimpleNamespace(temp_c=c, sensor="spbm.tj_max")


def settings(**over):
    s = {"stop_c": 92.0, "hard_ceiling_c": 95.0, "warn_margin_c": 3.0, "warn_rearm_s": 60.0, "forecast": None}
    s.update(over)
    return s


def test_near_stop_level_fires_once_and_rearms_after_time_below(tmp_path):
    ev = Events()
    ins = Insight(settings(), ev, str(tmp_path / "live.json"), "run")
    for t, c in [(0, 85), (1, 89.0), (2, 90), (3, 88), (30, 89.5)]:
        ins.update(t, "RUNNING", hot(c), None, {})
    assert ev.kinds() == ["near_stop_level"]  # 30 s below is not long enough to re-arm
    assert ev.items[0]["warn_c"] == 89.0 and ev.items[0]["action"] == "none"
    for t, c in [(31, 80), (95, 80), (96, 89.2)]:
        ins.update(t, "RUNNING", hot(c), None, {})
    assert ev.kinds() == ["near_stop_level", "near_stop_level"]


def test_warning_can_be_turned_off(tmp_path):
    ev = Events()
    ins = Insight(settings(warn_margin_c=None), ev, None, "run")
    ins.update(0, "RUNNING", hot(91), None, {})
    assert ev.kinds() == []


def test_forecast_alarm_on_a_power_jump_before_the_temperature_moves(tmp_path):
    ev = Events()
    path = str(tmp_path / "live.json")
    ins = Insight(settings(forecast=FORECAST), ev, path, "run")
    e = 0.0
    for t in range(60):  # steady: 20 W GPU, 5 W CPU
        e += 5.0
        ins.update(t, "RUNNING", hot(80), SimpleNamespace(power_w=20.0), {"energy_j": {"cpu_p": e}})
    assert "forecast_alarm" not in ev.kinds()
    e += 25.0  # CPU jumps to 25 W, GPU to 40 W; the reading is still 80 C
    ins.update(60, "RUNNING", hot(80), SimpleNamespace(power_w=40.0), {"energy_j": {"cpu_p": e}})
    alarm = [x for x in ev.items if x["event"] == "forecast_alarm"]
    assert len(alarm) == 1 and alarm[0]["forecast_c"] >= 92.0 and alarm[0]["action"].startswith("none")
    live = json.load(open(path))
    assert live["role"] == "run" and live["hottest_c"] == 80 and live["forecast_c"] >= 92.0
    assert live["gpu_w"] == 40.0 and live["cpu_w"] == 25.0 and live["warn_c"] == 89.0


def test_no_forecast_without_cpu_power(tmp_path):
    ev = Events()
    ins = Insight(settings(forecast=FORECAST), ev, str(tmp_path / "live.json"), "run")
    ins.update(0, "RUNNING", hot(80), SimpleNamespace(power_w=60.0), {})
    assert ins.forecast_c is None and "forecast_alarm" not in ev.kinds()


def test_live_view_never_raises(tmp_path):
    ins = Insight(settings(), Events(), str(tmp_path / "no" / "\0bad"), "run")
    ins.update(0, "RUNNING", hot(80), None, {})  # an unwritable path must not disturb the guard


def test_live_status_picks_the_freshest_and_marks_stale(tmp_path):
    s = {"run_dir": str(tmp_path)}
    assert api.live_status(s) is None
    import time
    json.dump({"wall": time.time() - 100, "role": "run"}, open(os.path.join(str(tmp_path), "live.json"), "w"))
    json.dump({"wall": time.time(), "role": "record"}, open(os.path.join(str(tmp_path), "live_record.json"), "w"))
    view = api.live_status(s)
    assert view["role"] == "record" and view["fresh"]
    os.remove(os.path.join(str(tmp_path), "live_record.json"))
    view = api.live_status(s)
    assert view["role"] == "run" and not view["fresh"]


def test_estimate_safe_unsafe_and_unavailable():
    s = settings(forecast=FORECAST)
    ok = api.estimate(20.0, 5.0, s)          # 40 + 12 + 9 = 61 C
    assert ok["available"] and ok["settled_c"] == 61.0 and ok["safe"]
    hot_run = api.estimate(50.0, 15.0, s)    # 40 + 30 + 27 = 97 C
    assert not hot_run["safe"]
    assert api.estimate(20.0, 5.0, settings())["available"] is False


def test_forecast_setting_is_checked():
    _check_forecast(None)
    _check_forecast(dict(FORECAST))
    with pytest.raises(SettingsError):
        _check_forecast({"a_c": 1})
    with pytest.raises(SettingsError):
        _check_forecast(dict(FORECAST, tau_s=0))


def test_gb10_profile_carries_the_fitted_formula():
    from heatguard.profiles import discover_platforms, load_profile, profile_values
    path = discover_platforms().get("gb10")
    if path is None:
        pytest.skip("heatguard-gb10 not installed")
    values, prov = profile_values(load_profile(path), "/nonexistent")
    _check_forecast(values["forecast"])
    assert prov["forecast"] == "profile:measured"


def test_cli_estimate_and_live(tmp_path, capsys):
    from heatguard.cli import cmd_estimate, cmd_live
    s = settings(forecast=FORECAST, run_dir=str(tmp_path))
    assert cmd_estimate(s, 20.0, 5.0, None) == 0
    assert cmd_estimate(s, 50.0, 15.0, None) == 1
    assert cmd_estimate(settings(), 20.0, 5.0, None) == 2
    assert cmd_live(s, 5.0) == 1  # nothing written yet


def test_levels_report_the_machine_values_and_their_source(tmp_path):
    from conftest import make_settings
    s = make_settings(tmp_path, hard_ceiling_c=95.0)
    lv = api.levels(s)
    assert lv["stop_c"] == 92.0 and lv["warn_c"] == 89.0 and lv["hard_ceiling_c"] == 95.0
    assert lv["start_cap_c"] == 53.0  # fixed mode: the start level is the cap
    assert "stop_c" in lv["provenance"]


def test_plain_heatguard_prints_the_overview(capsys):
    from heatguard.cli import main
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "heatguard run -- <command>" in out and "heatguard levels" in out


def test_run_without_a_command_says_how(tmp_path, capsys):
    from heatguard.cli import cmd_run
    from conftest import make_settings
    assert cmd_run(make_settings(tmp_path), []) == 2
    assert "heatguard run -- python train.py" in capsys.readouterr().err


def test_levels_say_whether_run_would_protect(tmp_path):
    from conftest import make_settings
    lv = api.levels(make_settings(tmp_path))
    assert lv["would_protect"] is True and lv["refusal"] is None  # an operator-named source protects
    s = dict(make_settings(tmp_path), sensor_source=None,
             _profile={"platform": "gb10", "validation_status": "provisional", "chip_sensors": {}},
             allow_provisional=False)
    from heatguard import parts
    orig = parts.build_sensors
    parts.build_sensors = lambda settings: (object(), None)
    try:
        lv = api.levels(s)
    finally:
        parts.build_sensors = orig
    assert lv["provisional"] is True and lv["would_protect"] is False and "provisional" in lv["refusal"]
