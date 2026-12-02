"""Shared test helpers: settings in a temp folder, a fake launcher, a ready watchdog."""

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "python"))

from heatguard.clock import FakeClock  # noqa: E402
from heatguard.idle import PlaceholderIdleVerifier  # noqa: E402
from heatguard.sensors import FakeSensorSource  # noqa: E402
from heatguard.settings import load_settings  # noqa: E402
from heatguard.watchdog import Watchdog  # noqa: E402
from heatguard.workload import WorkloadHandle  # noqa: E402


def make_settings(tmp_path, **extra):
    """Valid settings with every file inside tmp_path; short holds for speed."""
    values = {
        "sensor_source": "heatguard.sensors:FakeSensorSource", "sensor_loss_s": 3.0,
        "start_max_c": 53.0, "start_hold_s": 30.0, "stop_c": 92.0, "stop_hits": 2,
        "resume_max_c": 70.0, "resume_hold_s": 60.0, "escalation_stops": 3,
        "escalation_window_s": 3600.0, "restart_ceiling": 200,
        "state_dir": str(tmp_path / "state"), "run_dir": str(tmp_path / "run"),
        "lock_path": str(tmp_path / "heatguard.lock"), "idle_placeholder_wait_s": 5.0,
        "stop_grace_s": 10.0, "use_systemd_scope": "never",
    }
    values.update(extra)
    return load_settings(env={}, overrides=["%s=%s" % (k, _json(v)) for k, v in values.items()])


def _json(v):
    import json
    return json.dumps(v)


class FakeLauncher(object):
    """In-memory workloads: tests decide when they exit or die."""

    supervision = "process_group_only"

    def __init__(self):
        self.launched = []
        self.alive_set = set()
        self.exit_codes = {}
        self.stubborn = set()  # ignore SIGTERM, die only on kill
        self.terminated, self.killed = [], []

    def launch(self, command, run_index):
        pid = 5000 + len(self.launched)
        self.launched.append(list(command))
        self.alive_set.add(pid)
        return WorkloadHandle(list(command), pid, 1, self.supervision)

    def poll_exit(self, handle):
        return self.exit_codes.get(handle.leader_pid)

    def members(self, handle):
        return [handle.leader_pid] if handle.leader_pid in self.alive_set else []

    def alive(self, handle):
        return handle.leader_pid in self.alive_set

    def terminate(self, handle):
        self.terminated.append(handle.leader_pid)
        if handle.leader_pid not in self.stubborn:
            self.alive_set.discard(handle.leader_pid)

    def kill(self, handle):
        self.killed.append(handle.leader_pid)
        self.alive_set.discard(handle.leader_pid)

    def finish(self, pid, code):
        """The workload exits on its own."""
        self.alive_set.discard(pid)
        self.exit_codes[pid] = code


class Rig(object):
    """A watchdog with fake parts, plus helpers to drive time."""

    def __init__(self, tmp_path, **extra):
        self.clock = FakeClock()
        self.settings = make_settings(tmp_path, **extra)
        self.sensors = FakeSensorSource({"temp_c": 45.0})
        self.sensors.clock = self.clock
        self.launcher = FakeLauncher()
        self.idle = PlaceholderIdleVerifier(self.settings["idle_placeholder_wait_s"])
        self.dog = Watchdog(self.settings, ["work"], self.sensors, self.launcher, self.idle, self.clock)

    def run_for(self, seconds, step=1.0):
        """Tick once per step for the given time."""
        t = 0.0
        while t < seconds:
            self.dog.tick()
            self.clock.advance(step)
            t += step

    def until(self, state, limit=1000):
        """Tick until the state is reached; fail after limit ticks."""
        for _ in range(limit):
            if self.dog.state is state:
                return
            self.dog.tick()
            self.clock.advance(1.0)
        raise AssertionError("never reached %s, stuck in %s" % (state, self.dog.state))

    def events(self):
        import json
        with open(self.dog.paths["events"]) as f:
            return [json.loads(line) for line in f]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.dog.lock.release()


@pytest.fixture
def rig_factory(tmp_path):
    made = []

    def build(**extra):
        r = Rig(tmp_path, **extra)
        made.append(r)
        return r
    yield build
    for r in made:
        r.dog.lock.release()


# ----- GB10 fixtures (values from the GN100 sensor read of Dec 1, 2026) ---------------------

ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "packages", "heatguard-gb10", "python"))
GB10_PROFILE = os.path.join(ROOT, "packages", "heatguard-gb10", "python", "heatguard_gb10", "gb10.json")

GN100_ZONES = [76600, 65600, 74000, 65900, 65700, 76700, 71600]
GN100_HWMON = [
    ("acpi_fan", []),
    ("acpitz", [("temp%d" % (i + 1), None, v, None) for i, v in enumerate(
        [76700, 65600, 74100, 65900, 65700, 76700, 71600])]),
    ("nvme", [("temp1", "Composite", 56850, 84850, 82850), ("temp2", "Sensor 1", 60850, None, 65261850),
              ("temp3", "Sensor 2", 56850, None, 65261850)]),  # as on the GN100: real Composite limits,
                                                               # 65535 K placeholders on sensors 1 and 2
    ("mlx5", [("temp1", "asic", 65000, 105000)]),  # network ports: crit 105 C (GN100, Dec 2)
    ("mlx5", [("temp1", "asic", 65000, 105000)]),
    ("spbm", [("temp1", "tj_max", 34990, None), ("temp2", "cpu_e_clu0", 33900, None),
              ("temp3", "cpu_p_clu0", 34740, None), ("temp4", "cpu_e_clu1", 33930, None),
              ("temp5", "cpu_p_clu1", 33910, None), ("temp6", "gpu", 34990, None),
              ("temp7", "soc", 34480, None), ("temp8", "dla", 27290, None)]),
    ("mt7925_phy0", [("temp1", None, 61000, None)]),
]


def make_sysfs(base, zones=None, hwmon=None, skip_zones=()):
    """A fake /sys/class/thermal and /sys/class/hwmon; returns (thermal_root, hwmon_root)."""
    thermal, hw = os.path.join(base, "thermal"), os.path.join(base, "hwmon")
    for i, raw in enumerate(GN100_ZONES if zones is None else zones):
        if i in skip_zones:
            continue
        d = os.path.join(thermal, "thermal_zone%d" % i)
        os.makedirs(d)
        open(os.path.join(d, "type"), "w").write("acpitz\n")
        open(os.path.join(d, "temp"), "w").write("%d\n" % raw)
    for n, (name, channels) in enumerate(GN100_HWMON if hwmon is None else hwmon):
        d = os.path.join(hw, "hwmon%d" % n)
        os.makedirs(d)
        open(os.path.join(d, "name"), "w").write(name + "\n")
        for entry in channels:
            ch, label, raw, crit = entry[:4]
            mx = entry[4] if len(entry) > 4 else None
            open(os.path.join(d, ch + "_input"), "w").write("%d\n" % raw)
            if label:
                open(os.path.join(d, ch + "_label"), "w").write(label + "\n")
            if crit:
                open(os.path.join(d, ch + "_crit"), "w").write("%d\n" % crit)
            if mx:
                open(os.path.join(d, ch + "_max"), "w").write("%d\n" % mx)
    return thermal, hw


GN100_SPBM_POWER = {"sys_total": 61200000, "dc_input": 66000000, "gpu": 50400000, "cpu_p": 2100000}
GN100_SPBM_STATUS = {"prochot": 1, "pl_level": 1, "tj_max_c": 63}


def add_spbm_extras(hwmon_root, power=None, status=None):
    """Power rails and status files on the fake spbm device (values like the GN100, Dec 2)."""
    for d in os.listdir(hwmon_root):
        if open(os.path.join(hwmon_root, d, "name")).read().strip() != "spbm":
            continue
        for i, (label, uw) in enumerate(sorted((power or GN100_SPBM_POWER).items()), start=1):
            open(os.path.join(hwmon_root, d, "power%d_input" % i), "w").write("%d\n" % uw)
            open(os.path.join(hwmon_root, d, "power%d_label" % i), "w").write(label + "\n")
        open(os.path.join(hwmon_root, d, "energy1_input"), "w").write("123456000\n")
        open(os.path.join(hwmon_root, d, "energy1_label"), "w").write("gpu\n")
        for name, value in (status or GN100_SPBM_STATUS).items():
            open(os.path.join(hwmon_root, d, name), "w").write("%d\n" % value)


def set_zone(thermal_root, index, millic):
    """Change one zone's value in a fake tree."""
    open(os.path.join(thermal_root, "thermal_zone%d" % index, "temp"), "w").write("%d\n" % millic)
