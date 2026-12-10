"""Live view for any program: the near-stop warning, the power forecast and live.json.

Runs on every reading, in `heatguard run` and in `heatguard record`. It never stops
or pauses anything: it only writes events and one small JSON file that any program
can read at any time (heatguard.api.live_status, or `heatguard live`).

near_stop_level  the hottest reading reached stop_c - warn_margin_c (default 3 C).
                 On the GN100 supervisor traces (199 running hours) a 3 C margin warned
                 of 74 % of climbs past 92 C with about 2 false alarms per running hour,
                 better than extending the temperature trend (analysis/compare_alarms_traces.py).
forecast_alarm   watch-only: the power forecast says the stop level will be reached
                 within forecast.horizon_s while the reading is still below the warning
                 level. Power rises before temperature, so this is the only signal that
                 can see the fastest climbs coming; it is recorded, not acted on, until
                 enough climbs show whether it is right (analysis/fit_heat_formula.py).
"""

import math
import os
from typing import Any, Dict, Optional

from heatguard.events import FORMAT
from heatguard.gpu import active_reasons, slow_labels
from heatguard.statefile import atomic_write_json

FORECAST_KEYS = ("a_c", "r_gpu_c_per_w", "r_cpu_c_per_w", "tau_s", "horizon_s", "cpu_energy_counter")
ALARM_GAP_S = 30.0  # forecast alarms closer than this are one event


def estimate_settled_c(forecast, gpu_w, cpu_w):
    # type: (Dict[str, Any], float, float) -> float
    """The temperature this power settles at: a + R_gpu x GPU W + R_cpu x CPU W."""
    return forecast["a_c"] + forecast["r_gpu_c_per_w"] * gpu_w + forecast["r_cpu_c_per_w"] * cpu_w


class Insight(object):
    """Warning, forecast and live file; one instance per watchdog or recorder."""

    def __init__(self, settings, events, live_path, role):
        # type: (Dict[str, Any], Any, Optional[str], str) -> None
        """role: "run" or "record" (written into live.json)."""
        self.s, self.events, self.live_path, self.role = settings, events, live_path, role
        stop = settings.get("stop_c")
        margin = settings.get("warn_margin_c")
        self.warn_c = stop - margin if stop is not None and margin is not None else None
        self.forecast = settings.get("forecast")
        self.near, self.below_since = False, None  # type: bool, Optional[float]
        self.sg = self.sc = None  # type: Optional[float]
        self.last_e = None  # type: Optional[tuple]
        self.last_t = None  # type: Optional[float]
        self.last_alarm = None  # type: Optional[float]
        self.forecast_c = self.gpu_w = self.cpu_w = None  # type: Optional[float]
        self.slowdown = None  # type: Optional[list]
        self.machine = {}  # type: Dict[str, Any]

    def update(self, wall, state, hottest, gpu, extras, machine=None):
        # type: (float, str, Any, Any, Dict[str, Any], Optional[Dict[str, Any]]) -> None
        """One reading: events when due, then live.json. Never raises."""
        self.machine = machine or {}
        try:
            value = round(hottest.temp_c, 2) if hottest is not None and hottest.temp_c is not None else None
            self._power(wall, gpu, extras)
            self._near(wall, state, hottest, value)
            self._forecast(wall, state, hottest, value)
            self._write(wall, state, hottest, value)
        except Exception:  # the live view must never disturb the guard
            pass

    def _power(self, wall, gpu, extras):
        # type: (float, Any, Dict[str, Any]) -> None
        """GPU watts as read; CPU watts from the cumulative energy counter."""
        self.gpu_w = getattr(gpu, "power_w", None) if gpu is not None else None
        mask = getattr(gpu, "reasons_mask", None) if gpu is not None else None
        self.slowdown = None if mask is None else slow_labels(active_reasons(mask))
        self.cpu_w = None
        if self.forecast:
            e = (extras.get("energy_j") or {}).get(self.forecast["cpu_energy_counter"])
            if e is not None and self.last_e is not None:
                dt, de = wall - self.last_e[0], e - self.last_e[1]
                if 0 < dt <= 10 and de >= 0:
                    self.cpu_w = de / dt
            self.last_e = (wall, e) if e is not None else None

    def _near(self, wall, state, hottest, value):
        # type: (float, str, Any, Optional[float]) -> None
        if self.warn_c is None or value is None:
            return
        if value >= self.warn_c:
            self.below_since = None
            if not self.near:
                self.near = True
                self.events.emit("near_stop_level", hottest_c=value, sensor=hottest.sensor, warn_c=self.warn_c,
                                 stop_c=self.s["stop_c"], state=state, action="none")
        elif self.near:
            self.below_since = self.below_since if self.below_since is not None else wall
            if wall - self.below_since >= self.s["warn_rearm_s"]:
                self.near = False

    def _forecast(self, wall, state, hottest, value):
        # type: (float, str, Any, Optional[float]) -> None
        """Each smoothed power moves toward the current power at the chip's warm-up speed."""
        f = self.forecast
        if not f or value is None or self.gpu_w is None or self.cpu_w is None:
            self.forecast_c = None
            if self.gpu_w is None or self.cpu_w is None:
                self.sg = self.sc = None  # a hole: start the smoothing again
            return
        dt = wall - self.last_t if self.last_t is not None else None
        self.last_t = wall
        if self.sg is None or dt is None or dt <= 0 or dt > 10:
            self.sg, self.sc = self.gpu_w, self.cpu_w
        else:
            k = 1.0 - math.exp(-dt / f["tau_s"])
            self.sg += k * (self.gpu_w - self.sg)
            self.sc += k * (self.cpu_w - self.sc)
        grow = 1.0 - math.exp(-f["horizon_s"] / f["tau_s"])
        rise = (f["r_gpu_c_per_w"] * (self.gpu_w - self.sg) + f["r_cpu_c_per_w"] * (self.cpu_w - self.sc)) * grow
        self.forecast_c = round(value + rise, 2)
        stop = self.s.get("stop_c")
        quiet = self.warn_c is None or value < self.warn_c
        if stop is not None and quiet and self.forecast_c >= stop and \
                (self.last_alarm is None or wall - self.last_alarm > ALARM_GAP_S):
            self.last_alarm = wall
            self.events.emit("forecast_alarm", hottest_c=value, sensor=hottest.sensor, forecast_c=self.forecast_c,
                             horizon_s=f["horizon_s"], stop_c=stop, gpu_w=round(self.gpu_w, 2),
                             cpu_w=round(self.cpu_w, 2), state=state, action="none (watch only)")

    def _write(self, wall, state, hottest, value):
        # type: (float, str, Any, Optional[float]) -> None
        if not self.live_path:
            return
        from heatguard import __version__
        atomic_write_json(self.live_path, {
            "format": FORMAT, "heatguard_version": __version__, "role": self.role, "pid": os.getpid(),
            "wall": round(wall, 3), "state": state, "hottest_c": value,
            "hottest_sensor": hottest.sensor if hottest is not None else None,
            "stop_c": self.s.get("stop_c"), "hard_ceiling_c": self.s.get("hard_ceiling_c"), "warn_c": self.warn_c,
            "near_stop": self.near, "forecast_c": self.forecast_c,
            "forecast_horizon_s": self.forecast["horizon_s"] if self.forecast else None,
            "gpu_slowdown": self.slowdown, "mem_available_gb": self.machine.get("mem_available_gb"),
            "fans_rpm": self.machine.get("fans") or None,
            "gpu_w": None if self.gpu_w is None else round(self.gpu_w, 2),
            "cpu_w": None if self.cpu_w is None else round(self.cpu_w, 2),
        }, durable=False)
