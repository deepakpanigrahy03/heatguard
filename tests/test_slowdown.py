"""GPU slowdowns labelled power / heat / other (items 2 and 3)."""

from types import SimpleNamespace

from heatguard.record import SessionSummary
from heatguard.slowdown import CounterTotals, SlowdownTracker


class Events(object):
    def __init__(self):
        self.items = []

    def emit(self, kind, **f):
        self.items.append(dict(f, event=kind))


def gpu(mask, counters=None):
    return SimpleNamespace(reasons_mask=mask, slowdown_us=counters, temp_c=70.0, power_w=60.0, clock_mhz=1500.0)


def c(power=0, sw_heat=0, hw_heat=0):
    return {"sw_power_cap": power, "sw_thermal_slowdown": sw_heat, "hw_thermal_slowdown": hw_heat,
            "hw_power_brake_slowdown": 0, "sync_boost": 0}


def test_started_and_ended_with_label_and_duration():
    ev = Events()
    t = SlowdownTracker(ev)
    t.update(0, "RUNNING", gpu(0))
    t.update(1, "RUNNING", gpu(0x4))          # power cap on
    t.update(2, "RUNNING", gpu(0x4 | 0x20))   # and too hot
    t.update(5, "RUNNING", gpu(0))
    kinds = [(e["event"], e["label"]) for e in ev.items]
    assert kinds == [("gpu_slowdown_started", "power"), ("gpu_slowdown_started", "heat"),
                     ("gpu_slowdown_ended", "heat"), ("gpu_slowdown_ended", "power")]
    assert ev.items[1]["reasons"] == ["sw_thermal_slowdown"]
    assert [e["duration_s"] for e in ev.items[2:]] == [3, 4]


def test_brief_heat_slowdown_between_readings_is_caught_by_the_counters():
    ev = Events()
    t = SlowdownTracker(ev)
    t.update(0, "RUNNING", gpu(0, c(hw_heat=2211200)))
    t.update(1, "RUNNING", gpu(0, c(hw_heat=2411200)))  # 0.2 s of heat, never seen in the mask
    assert [e["event"] for e in ev.items] == ["gpu_heat_slowdown_brief"]
    assert ev.items[0]["heat_us"] == 200000


def test_totals_by_reason_and_label_survive_a_driver_restart():
    tot = CounterTotals()
    assert tot.seconds() is None
    tot.update(c(power=1e6, sw_heat=0))
    tot.update(c(power=3e6, sw_heat=5e5))
    tot.update(c(power=1e5))                 # driver restarted: counters went down, step skipped
    tot.update(c(power=1.1e6, sw_heat=2.5e5))
    s = tot.seconds()
    assert s["by_reason"]["sw_power_cap"] == 3.0 and s["by_reason"]["sw_thermal_slowdown"] == 0.75
    assert s["by_label"] == {"heat": 0.75, "other": 0.0, "power": 3.0}


def test_summary_carries_slowdown_seconds(tmp_path):
    import json
    summ = SessionSummary()
    for counters in (c(hw_heat=0), c(hw_heat=2e6)):
        summ.update([], SimpleNamespace(power_w=None, clock_mhz=None, util_pct=None, slowdown_us=counters), {}, 50)
    path = str(tmp_path / "s.json")
    summ.write(path, {}, [])
    assert json.load(open(path))["gpu_slowdown_s"]["by_label"]["heat"] == 2.0


def test_no_gpu_reasons_no_events():
    ev = Events()
    t = SlowdownTracker(ev)
    t.update(0, "RUNNING", gpu(None))
    t.update(1, "RUNNING", None)
    assert ev.items == []
