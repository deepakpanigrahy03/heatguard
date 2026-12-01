"""Minimal absolute rules for step 1: holds, stop count, sensor loss, escalation.

These are small and free of I/O so the state machine can be tested without
hardware. Profiles, coverage rules and the rate-of-rise rule replace and extend
them in a later step. Every duration uses monotonic time.
"""

from typing import List, Optional

from heatguard.sensors import FRESH, Reading


class HoldTimer(object):
    """True once a condition has held without a break for hold_s seconds."""

    def __init__(self, hold_s):
        # type: (float) -> None
        """hold_s from settings."""
        self.hold_s = hold_s
        self._since = None  # type: Optional[float]

    def update(self, ok, now_mono):
        # type: (bool, float) -> bool
        """Feed one observation; any break restarts the hold from zero."""
        if not ok:
            self._since = None
            return False
        if self._since is None:
            self._since = now_mono
        return now_mono - self._since >= self.hold_s

    def reset(self):
        # type: () -> None
        """Forget progress (used on every state change)."""
        self._since = None


class StopCounter(object):
    """Counts consecutive readings at or above the stop level."""

    def __init__(self, stop_c, hits):
        # type: (float, int) -> None
        """stop_c and hits from settings."""
        self.stop_c, self.hits, self.count = stop_c, hits, 0

    def update(self, hottest_c):
        # type: (Optional[float]) -> bool
        """True when the stop rule fires; a missing value is not a hot value."""
        self.count = self.count + 1 if hottest_c is not None and hottest_c >= self.stop_c else 0
        return self.count >= self.hits


class SensorMonitor(object):
    """Tracks whether monitoring is working, and since when it is not."""

    def __init__(self, loss_s, required, start_mono):
        # type: (float, List[str], float) -> None
        """Loss is counted from start, so a reader that never works also trips."""
        self.loss_s, self.required = loss_s, set(required)
        self.last_ok = start_mono
        self.hottest = None  # type: Optional[Reading]

    def update(self, readings, hottest, now_mono):
        # type: (Optional[List[Reading]], Optional[Reading], float) -> None
        """readings is None when the reader raised."""
        self.hottest = hottest
        if self._ok(readings, hottest):
            self.last_ok = now_mono

    def _ok(self, readings, hottest):
        # type: (Optional[List[Reading]], Optional[Reading]) -> bool
        """Ok means a fresh hottest value and every required sensor fresh."""
        if readings is None or hottest is None:
            return False
        fresh = {r.sensor for r in readings if r.quality == FRESH and r.temp_c is not None}
        return self.required.issubset(fresh)

    def lost(self, now_mono):
        # type: (float) -> bool
        """True once monitoring has not been ok for loss_s seconds."""
        return now_mono - self.last_ok >= self.loss_s


class Escalation(object):
    """Too many thermal stops in a window: stop retrying and wait for a person."""

    def __init__(self, stops, window_s):
        # type: (int, float) -> None
        """stops and window_s from settings."""
        self.stops, self.window_s = stops, window_s
        self._times = []  # type: List[float]

    def record(self, now_mono):
        # type: (float) -> None
        """Note one thermal stop."""
        self._times.append(now_mono)

    def exceeded(self, now_mono):
        # type: (float) -> bool
        """True when the window holds at least the configured number of stops."""
        self._times = [t for t in self._times if now_mono - t <= self.window_s]
        return len(self._times) >= self.stops
