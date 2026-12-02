"""Policy helpers with no input or output: alias checks, component limits,
rate of rise and the loaded-idle floor. The watchdog calls them every tick.
"""

from collections import deque
from typing import Deque, List, NamedTuple, Optional, Tuple

from heatguard.sensors import CHIP, COMPONENT, FRESH, Reading


def alias_spreads(readings, tolerance_c):
    # type: (List[Reading], float) -> List[Tuple[str, float]]
    """Alias groups whose members disagree by more than tolerance_c: (group, spread)."""
    groups = {}  # type: dict
    for r in readings:
        if r.kind == CHIP and r.quality == FRESH and r.temp_c is not None and r.group:
            groups.setdefault(r.group, []).append(r.temp_c)
    spreads = [(g, max(v) - min(v)) for g, v in groups.items() if len(v) > 1]
    return sorted((g, round(s, 2)) for g, s in spreads if s > tolerance_c)


def hot_components(readings, margin_c):
    # type: (List[Reading], float) -> List[Reading]
    """Components at or above their own critical limit minus margin_c."""
    return [r for r in readings if r.kind == COMPONENT and r.quality == FRESH and r.temp_c is not None
            and r.limit_c is not None and r.temp_c >= r.limit_c - margin_c]


def components_at_limit(readings, devices):
    # type: (List[Reading], List[str]) -> List[Reading]
    """Components of the listed device kinds (e.g. "nvme") at or above their own limit."""
    wanted = set(devices)
    return [r for r in readings if r.kind == COMPONENT and r.quality == FRESH and r.temp_c is not None
            and r.limit_c is not None and r.temp_c >= r.limit_c and (r.raw or {}).get("device") in wanted]


def guarded_summary(readings, stop_devices, missing_expected):
    # type: (List[Reading], List[str], List[int]) -> dict
    """Which sensors decide, which are judged against their own limit, which are only recorded."""
    deciding, components, recorded = [], [], []
    for r in readings:
        if r.kind == CHIP and r.quality == FRESH and r.temp_c is not None:
            deciding.append({"sensor": r.sensor, "group": r.group, "label": r.label, "value_c": r.temp_c})
        elif r.kind == COMPONENT:
            device = (r.raw or {}).get("device")
            components.append({"sensor": r.sensor, "value_c": r.temp_c, "limit_c": r.limit_c,
                               "limit_source": (r.raw or {}).get("limit_source"),
                               "action": "stop" if device in stop_devices and r.limit_c is not None else "record"})
        else:
            why = "GPU's own temperature: recorded, never decides" if r.kind != CHIP else "quality %s" % r.quality
            recorded.append({"sensor": r.sensor, "why": why})
    groups = sorted({d["group"] for d in deciding if d["group"]})
    return {"deciding": deciding, "deciding_points": groups, "components": components,
            "recorded_only": recorded, "missing_expected_zones": missing_expected}


def least_squares_slope(points):
    # type: (List[Tuple[float, float]]) -> Optional[float]
    """Slope of y over t (units of y per second); None with fewer than two distinct times."""
    n = len(points)
    if n < 2:
        return None
    mt = sum(t for t, _ in points) / n
    my = sum(y for _, y in points) / n
    den = sum((t - mt) ** 2 for t, _ in points)
    if den == 0:
        return None
    return sum((t - mt) * (y - my) for t, y in points) / den


def median(values):
    # type: (List[float]) -> Optional[float]
    """Middle value; None for an empty list."""
    s = sorted(values)
    if not s:
        return None
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0


class RateRule(object):
    """Projected temperature = current + slope x stop_delay_s; fires at or above stop_c.

    A short-horizon operational estimate, not a prediction of the thermal path.
    It can only add a stop: a noisy or negative slope never cancels or delays the
    absolute rule (the watchdog checks the absolute rule independently). Off
    until calibration supplies window_s and stop_delay_s.
    """

    def __init__(self, enabled, window_s, stop_delay_s, stop_c, min_points):
        # type: (bool, float, float, float, int) -> None
        """All values from settings."""
        self.enabled, self.window_s, self.stop_delay_s, self.stop_c = enabled, window_s, stop_delay_s, stop_c
        self.min_points = min_points
        self.points = deque()  # type: Deque[Tuple[float, float]]
        self.last_projection = None  # type: Optional[float]

    def update(self, now, value_c):
        # type: (float, Optional[float]) -> bool
        """Feed one value; True when the projection reaches stop_c."""
        if value_c is None:
            self.points.clear()  # a gap breaks the slope: start again
            return False
        self.points.append((now, value_c))
        while self.points and now - self.points[0][0] > self.window_s:
            self.points.popleft()
        slope = least_squares_slope(list(self.points)) if len(self.points) >= self.min_points else None
        if slope is None or self.stop_delay_s is None:
            self.last_projection = None  # no calibrated stop delay yet: nothing to project
        else:
            self.last_projection = value_c + max(slope, 0.0) * self.stop_delay_s
        return bool(self.enabled and self.last_projection is not None and self.last_projection >= self.stop_c)


class FloorResult(NamedTuple):
    """Outcome of one floor attempt."""

    stable: bool
    floor_c: Optional[float]
    idle_power_w: Optional[float]
    slope_c_per_min: Optional[float]
    samples: int
    window_s: float


class FloorMeter(object):
    """Measures the loaded-idle floor: a sliding window that counts only when flat."""

    def __init__(self, window_s, max_slope_c_per_min, min_points):
        # type: (float, float, int) -> None
        """All values from settings."""
        self.window_s, self.max_slope, self.min_points = window_s, max_slope_c_per_min, min_points
        self.points = deque()  # type: Deque[Tuple[float, float, Optional[float]]]

    def add(self, now, temp_c, power_w):
        # type: (float, Optional[float], Optional[float]) -> Optional[FloorResult]
        """Add one sample; a result once the window is full (stable or not)."""
        if temp_c is None:
            self.points.clear()  # monitoring gap: the window must be continuous
            return None
        self.points.append((now, temp_c, power_w))
        # Drop the oldest sample only while the rest still covers the whole window;
        # otherwise tick jitter keeps the window just short of full forever.
        while len(self.points) > 1 and now - self.points[1][0] >= self.window_s:
            self.points.popleft()
        span = self.points[-1][0] - self.points[0][0]
        if span < self.window_s or len(self.points) < self.min_points:
            return None
        slope = least_squares_slope([(t, c) for t, c, _ in self.points])
        per_min = None if slope is None else slope * 60.0
        powers = [p for _, _, p in self.points if p is not None]
        stable = per_min is not None and abs(per_min) <= self.max_slope
        return FloorResult(stable, median([c for _, c, _ in self.points]), median(powers),
                           None if per_min is None else round(per_min, 4), len(self.points), span)
