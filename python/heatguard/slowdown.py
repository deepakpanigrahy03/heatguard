"""When the GPU slows itself down, and why: power, heat or other (items 2 and 3).

The GPU lowers its own clock when it hits its power limit or gets too hot. The work
keeps running, slower, and nothing in the experiment notices. This records it:

  gpu_slowdown_started / gpu_slowdown_ended   a label (power, heat, other) turns on or off,
                                              from the active-reasons mask on each reading
  gpu_heat_slowdown_brief                     the counters moved for heat between two readings
                                              that both showed no heat slowdown (shorter than a reading)
  summary gpu_slowdown_s                      exact seconds slowed per reason and per label, from the
                                              GPU's own microsecond counters (differences, so a driver
                                              restart in the middle does not count twice)
"""

from typing import Any, Dict, Optional

from heatguard.gpu import SLOW_LABEL, SLOW_REASONS, active_reasons, slow_labels


class CounterTotals(object):
    """Adds up the positive differences of the cumulative slowdown counters."""

    def __init__(self):
        # type: () -> None
        self.last = None  # type: Optional[Dict[str, float]]
        self.us = {r: 0.0 for r in SLOW_REASONS}  # type: Dict[str, float]
        self.seen = False

    def update(self, counters):
        # type: (Optional[Dict[str, float]]) -> Dict[str, float]
        """Fold one reading in; returns this step's increase per reason (microseconds)."""
        step = {r: 0.0 for r in SLOW_REASONS}
        if not counters:
            return step
        self.seen = True
        if self.last is not None:
            for r in SLOW_REASONS:
                a, b = self.last.get(r), counters.get(r)
                if a is not None and b is not None and b >= a:  # b < a: the driver restarted; skip this step
                    step[r] = b - a
                    self.us[r] += step[r]
        self.last = dict(counters)
        return step

    def seconds(self):
        # type: () -> Optional[Dict[str, Any]]
        """{"by_reason": {...}, "by_label": {...}} in seconds; None when the GPU gave no counters."""
        if not self.seen:
            return None
        by_label = {}  # type: Dict[str, float]
        for r, us in self.us.items():
            label = SLOW_LABEL[r]
            by_label[label] = by_label.get(label, 0.0) + us
        return {"by_reason": {r: round(us / 1e6, 3) for r, us in self.us.items()},
                "by_label": {k: round(v / 1e6, 3) for k, v in sorted(by_label.items())}}


class SlowdownTracker(object):
    """Events for slowdowns starting and ending; one per watchdog or recorder."""

    def __init__(self, events):
        # type: (Any) -> None
        self.events = events
        self.active = {}  # type: Dict[str, float]  label -> wall when it started
        self.totals = CounterTotals()

    def update(self, wall, state, gpu):
        # type: (float, str, Any) -> None
        """One GPU reading. Never raises: recording must not disturb the guard."""
        try:
            self._update(wall, state, gpu)
        except Exception:
            pass

    def _update(self, wall, state, gpu):
        # type: (float, str, Any) -> None
        if gpu is None:
            return
        mask = getattr(gpu, "reasons_mask", None)
        step = self.totals.update(getattr(gpu, "slowdown_us", None))
        if mask is None:
            return
        names = active_reasons(mask)
        now_on = set(slow_labels(names))
        for label in sorted(now_on - set(self.active)):
            self.active[label] = wall
            self.events.emit("gpu_slowdown_started", label=label,
                             reasons=[n for n in names if SLOW_LABEL.get(n, "other") == label],
                             state=state, gpu_temp_c=gpu.temp_c, gpu_power_w=gpu.power_w, gpu_clock_mhz=gpu.clock_mhz)
        for label in sorted(set(self.active) - now_on):
            began = self.active.pop(label)
            self.events.emit("gpu_slowdown_ended", label=label, duration_s=round(wall - began, 3), state=state)
        heat_us = step["sw_thermal_slowdown"] + step["hw_thermal_slowdown"]
        if heat_us > 0 and "heat" not in now_on:
            self.events.emit("gpu_heat_slowdown_brief", heat_us=heat_us, state=state, gpu_temp_c=gpu.temp_c,
                             note="slowed for heat between two readings")
