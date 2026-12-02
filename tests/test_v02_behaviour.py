"""0.2.0 behaviour: floor (A6), deciding sensor (A7), rate rule, components, CSV, hardware idle (A5)."""

import csv
import glob
import http.server
import json
import threading

import pytest

from heatguard.gpu import GpuSample, PowerReader
from heatguard.idle import EngineCheck, HardwareIdleVerifier
from heatguard.policy import FloorMeter, RateRule
from heatguard.record import SamplesCsv
from heatguard.sensors import COMPONENT, FRESH, Reading
from heatguard.states import State

from conftest import Rig


class FakePower(object):
    """Power and utilisation the test sets."""

    def __init__(self, power=50.0, util=0.0):
        self.power, self.util = power, util

    def read(self):
        return GpuSample("NVIDIA GB10", 60.0, self.power, self.util, 0.0, "fake")


def floor_rig(tmp_path, **extra):
    values = dict(start_mode="floor", start_max_c=None, start_cap_c=80.0, floor_max_c=78.0,
                  floor_settle_s=300.0, floor_window_s=120.0, floor_max_slope_c_per_min=0.2,
                  floor_margin_c=5.0, floor_timeout_s=600.0, resume_max_c=70.0)
    values.update(extra)
    rig = Rig(tmp_path, **values)
    rig.dog.power_reader = FakePower()
    return rig


# ----- floor (A6) ------------------------------------------------------------

def test_floor_waits_for_settle_then_sets_levels(tmp_path):
    rig = floor_rig(tmp_path)
    rig.sensors.temp_c = 72.0
    rig.dog.start()
    rig.run_for(299)
    assert rig.dog.start_level is None  # still settling: the server may be loading
    rig.run_for(125)
    assert rig.dog.start_level == 77.0 and rig.dog.resume_level == 77.0  # resume raised to the start level
    ev = [e for e in rig.events() if e["kind"] == "floor_measured"][0]
    assert ev["outcome"] == "ok" and ev["floor_c"] == 72.0 and ev["sensor"] == "fake0"
    assert ev["idle_power_w"] == 50.0
    rig.until(State.RUNNING)
    rig.dog.lock.release()


def test_cooling_machine_cannot_set_its_own_floor(tmp_path):
    """A machine still warm from earlier work is cooling: its slope rejects the window."""
    rig = floor_rig(tmp_path, floor_timeout_s=200.0)
    rig.sensors.temp_c = 85.0
    rig.dog.start()
    rig.run_for(300)
    for _ in range(220):
        rig.sensors.temp_c -= 0.02  # 1.2 C per minute
        rig.run_for(1)
    assert rig.dog.state is State.PAUSED_ALERT and rig.dog.pause_reason == "floor_not_stable"
    assert rig.launcher.launched == []
    rig.dog.lock.release()


def test_floor_too_high_refuses(tmp_path):
    rig = floor_rig(tmp_path)
    rig.sensors.temp_c = 79.0
    rig.dog.start()
    rig.until(State.PAUSED_ALERT)
    assert rig.dog.pause_reason == "floor_too_high" and rig.launcher.launched == []
    rig.dog.lock.release()


def test_start_capped(tmp_path):
    rig = floor_rig(tmp_path, floor_max_c=78.0, start_cap_c=80.0, floor_margin_c=5.0)
    rig.sensors.temp_c = 77.5
    rig.dog.start()
    rig.run_for(430)
    assert rig.dog.start_level == 80.0
    rig.dog.lock.release()


def test_floor_measured_once_per_session(tmp_path):
    rig = floor_rig(tmp_path, test_mode=True)
    rig.sensors.temp_c = 60.0
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.COOLING)
    rig.sensors.temp_c = 60.0
    rig.until(State.RUNNING)
    assert len([e for e in rig.events() if e["kind"] == "floor_measured"]) == 1
    rig.dog.lock.release()


def test_settle_zero_allowed(tmp_path):
    rig = floor_rig(tmp_path, floor_settle_s=0.0)
    rig.sensors.temp_c = 60.0
    rig.dog.start()
    rig.run_for(125)
    assert rig.dog.start_level == 65.0
    rig.dog.lock.release()


def test_floor_meter_with_jittery_ticks():
    """Real ticks are never exactly 1 s apart: the window must still fill."""
    m = FloorMeter(8.0, 0.2, 5)
    results = [m.add(1000.0 + i * 1.0007, 60.0, 30.0) for i in range(12)]
    assert any(r is not None and r.stable for r in results)


def test_floor_meter_window_logic():
    m = FloorMeter(10.0, 0.2, 5)
    out = [m.add(float(t), 70.0, 40.0) for t in range(12)]
    final = [o for o in out if o is not None][-1]
    assert final.stable and final.floor_c == 70.0 and final.idle_power_w == 40.0
    assert m.add(12.0, None, None) is None and len(m.points) == 0  # a gap restarts the window


# ----- deciding sensor (A7) -------------------------------------------------

def test_stop_start_resume_records_name_the_sensor(rig_factory):
    rig = rig_factory(test_mode=True)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.COOLING)
    rig.sensors.temp_c = 50.0
    rig.until(State.RUNNING)
    by_kind = {e["kind"]: e for e in rig.events()}
    for kind in ("stop_rule", "start_rule_met", "resume_rule_met"):
        assert by_kind[kind]["sensor"] == "fake0", kind
    assert by_kind["stop_rule"]["value_c"] == 93.0


# ----- rate rule ------------------------------------------------------------

SPIKE = [90.0, 90.4, 90.8, 91.0, 92.4, 93.8, 95.3]  # shape of the Nov 30 one-second spike, stretched


def test_rate_rule_off_by_default_never_fires():
    r = RateRule(False, 10.0, 3.0, 92.0, 3)
    assert not any(r.update(float(t), v) for t, v in enumerate(SPIKE))


def test_rate_rule_fires_before_absolute_when_enabled():
    r = RateRule(True, 10.0, 3.0, 92.0, 3)
    fired = [r.update(float(t), v) for t, v in enumerate(SPIKE)]
    assert fired.index(True) <= 3  # projection reaches 92 C while the reading is still at or below 91 C


def test_negative_slope_projects_no_lower_than_now():
    r = RateRule(True, 10.0, 30.0, 92.0, 3)
    for t, v in enumerate([95.0, 94.0, 93.0]):
        r.update(float(t), v)
    assert r.last_projection == 93.0  # falling: projection = current value, never below it


def test_rate_stop_in_watchdog(rig_factory):
    rig = rig_factory(rate_rule_enabled=True, rate_stop_delay_s=5.0, rate_window_s=10.0, rate_min_points=3)
    rig.dog.start()
    rig.until(State.RUNNING)
    for v in (60.0, 64.0, 68.0, 72.0, 76.0, 80.0):
        rig.sensors.temp_c = v
        rig.run_for(1)
    assert rig.dog.state is not State.RUNNING and rig.dog.last_stop_reason == "rate_of_rise"


# ----- components -----------------------------------------------------------

class ComponentSource(object):
    """Wraps a rig's fake source to add one NVMe component reading."""

    def __init__(self, inner, temp, limit):
        self.inner, self.temp, self.limit = inner, temp, limit

    def read(self):
        return self.inner.read() + [Reading("nvme.composite", self.temp, FRESH, 0.0,
                                            {"device": "nvme", "limit_source": "max"}, COMPONENT,
                                            "nvme.composite", None, self.limit)]

    def hottest(self):
        return self.inner.hottest()


def test_component_warning_records_but_does_not_stop(rig_factory):
    rig = rig_factory(component_stop_devices=["nvme"])
    rig.dog.sensors = ComponentSource(rig.sensors, 79.0, 82.85)  # within 5 C of its limit: warning only
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.run_for(5)
    assert rig.dog.state is State.RUNNING
    assert any(e["kind"] == "component_hot" and e["sensor"] == "nvme.composite" for e in rig.events())


def test_ssd_at_its_own_limit_stops(rig_factory):
    rig = rig_factory(component_stop_devices=["nvme"])
    rig.dog.sensors = ComponentSource(rig.sensors, 40.0, 82.85)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.dog.sensors.temp = 83.0
    rig.until(State.PAUSED_ALERT)
    assert rig.dog.pause_reason == "component_limit"
    ev = [e for e in rig.events() if e["kind"] == "component_limit"][0]
    assert ev["limit_c"] == 82.85 and ev["limit_source"] == "max"


def test_device_not_listed_never_stops(rig_factory):
    rig = rig_factory(component_stop_devices=[])
    rig.dog.sensors = ComponentSource(rig.sensors, 99.0, 82.85)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.run_for(5)
    assert rig.dog.state is State.RUNNING


def test_sensors_guarded_event_at_start(rig_factory):
    rig = rig_factory()
    rig.dog.start()
    ev = [e for e in rig.events() if e["kind"] == "sensors_guarded"]
    assert len(ev) == 1 and ev[0]["deciding"][0]["sensor"] == "fake0"
    rig.dog.lock.release()


# ----- 1 s CSV ----------------------------------------------------------------

def test_csv_rows_with_every_sensor(rig_factory, tmp_path):
    rig = rig_factory()
    rig.dog.recorder = SamplesCsv(str(tmp_path / "state"), rig.dog.session_id, rig.dog.id)
    rig.dog.start()
    rig.run_for(5)
    rig.dog.recorder.close()
    rows = list(csv.DictReader(open(glob.glob(str(tmp_path / "state" / "samples_*.csv"))[0])))
    assert len(rows) == 5 and rows[0]["hottest_sensor"] == "fake0" and rows[0]["fake0_c"] == "45.0"
    assert rows[-1]["state"] in ("WAIT_START", "RUNNING")
    rig.dog.lock.release()


# ----- hardware idle (A5) -----------------------------------------------------

def test_idle_verified_after_hold():
    p = FakePower(52.0, 1.0)
    v = HardwareIdleVerifier(p, 50.0, 5.0, 5.0, 10.0, 120.0)
    v.start(0.0)
    assert all(v.poll(float(t)) is None for t in range(10))
    assert v.poll(10.0).verified


def test_busy_gpu_not_verified_at_timeout():
    v = HardwareIdleVerifier(FakePower(90.0, 80.0), 50.0, 5.0, 5.0, 10.0, 30.0)
    v.start(0.0)
    results = [v.poll(float(t)) for t in range(31)]
    final = [r for r in results if r is not None][0]
    assert not final.verified and "90.0 W" in final.note


def test_power_dip_restarts_hold():
    p = FakePower(52.0, 0.0)
    v = HardwareIdleVerifier(p, 50.0, 5.0, 5.0, 10.0, 120.0)
    v.start(0.0)
    for t in range(8):
        v.poll(float(t))
    p.power = 70.0
    assert v.poll(8.0) is None
    p.power = 52.0
    assert v.poll(17.0) is None and v.poll(26.0) is None and v.poll(27.0).verified  # hold restarted at 17


def test_no_reference_never_verifies():
    v = HardwareIdleVerifier(FakePower(), None, 5.0, 5.0, 1.0, 5.0)
    v.start(0.0)
    final = [v.poll(float(t)) for t in range(6)][-1]
    assert not final.verified and "no loaded-idle power reference" in final.note


class Metrics(http.server.BaseHTTPRequestHandler):
    body = ""

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(Metrics.body.encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def metrics_server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), Metrics)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d/metrics" % srv.server_address[1]
    srv.shutdown()


def test_engine_check_busy_blocks_verification(metrics_server):
    Metrics.body = ('# HELP x\nvllm:num_requests_running{model_name="m"} 2.0\n'
                    'vllm:num_requests_waiting{model_name="m"} 0.0\n')
    eng = EngineCheck(metrics_server, ["vllm:num_requests_running", "vllm:num_requests_waiting"], 2.0)
    assert eng.busy()[0] is True
    v = HardwareIdleVerifier(FakePower(50.0, 0.0), 50.0, 5.0, 5.0, 1.0, 3.0, eng)
    v.start(0.0)
    final = [v.poll(float(t)) for t in range(4)][-1]
    assert not final.verified and "server still busy" in final.note


def test_engine_check_zero_and_unreachable(metrics_server):
    Metrics.body = 'sglang:num_running_reqs{name="x"} 0\n'
    assert EngineCheck(metrics_server, ["sglang:num_running_reqs"], 2.0).busy() == (False, "")
    busy, note = EngineCheck("http://127.0.0.1:9/metrics", ["x"], 0.5).busy()
    assert busy is None and "unavailable" in note
    v = HardwareIdleVerifier(FakePower(50.0, 0.0), 50.0, 5.0, 5.0, 1.0, 5.0,
                             EngineCheck("http://127.0.0.1:9/metrics", ["x"], 0.5))
    v.start(0.0)
    assert v.poll(0.0) is None and v.poll(1.0).verified  # optional: the hardware decides


def test_hwmon_power_source(tmp_path):
    d = tmp_path / "hwmon0"
    d.mkdir()
    (d / "name").write_text("spbm\n")
    (d / "power1_input").write_text("41250000\n")
    (d / "power1_label").write_text("gpu\n")

    class G(object):
        def read(self):
            return GpuSample("NVIDIA GB10", 60.0, 55.0, 0.0, 0.0, "nvidia-smi")
    s = PowerReader("hwmon:spbm:gpu", G(), str(tmp_path)).read()
    assert s.power_w == pytest.approx(41.25) and s.util_pct == 0.0 and s.source == "hwmon:spbm:gpu"
    assert PowerReader("hwmon:spbm:missing", G(), str(tmp_path)).read().power_w is None
    with pytest.raises(ValueError):
        PowerReader("spbm", G(), str(tmp_path))


def test_idle_verified_in_full_cycle_restarts_without_person(rig_factory):
    """A thermal stop with real (fake-hardware) verification: no test_mode needed."""
    rig = rig_factory(idle_power_w=50.0)
    rig.dog.idle = HardwareIdleVerifier(FakePower(51.0, 0.0), 50.0, 5.0, 5.0, 10.0, 120.0)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.COOLING)
    rig.sensors.temp_c = 50.0
    rig.until(State.RUNNING)
    assert rig.dog.restart_count == 1
    assert any(e["kind"] == "idle_result" and e["verified"] for e in rig.events())
