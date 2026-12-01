"""Clocks: monotonic time for every duration, wall time only for records.

A monotonic clock only moves forward, so a change to the system date can never
shorten a cool-down, a hold or a sensor-loss timeout.
"""

import time


class SystemClock(object):
    """The real clocks of this machine."""

    def monotonic(self):
        # type: () -> float
        """Seconds on CLOCK_MONOTONIC (shared by all processes on one boot)."""
        return time.monotonic()

    def wall(self):
        # type: () -> float
        """Seconds since the epoch, for records only."""
        return time.time()

    def sleep(self, seconds):
        # type: (float) -> None
        """Sleep; negative values are treated as zero."""
        if seconds > 0:
            time.sleep(seconds)


class FakeClock(object):
    """Test clock whose two clocks can be moved independently."""

    def __init__(self, mono=1000.0, wall=1.7e9):
        # type: (float, float) -> None
        """Start values are arbitrary; only differences matter."""
        self._mono, self._wall = mono, wall

    def monotonic(self):
        # type: () -> float
        """Current fake monotonic time."""
        return self._mono

    def wall(self):
        # type: () -> float
        """Current fake wall time."""
        return self._wall

    def sleep(self, seconds):
        # type: (float) -> None
        """Sleeping advances both clocks, as on a real machine."""
        self.advance(max(0.0, seconds))

    def advance(self, seconds):
        # type: (float) -> None
        """Move both clocks forward together."""
        self._mono += seconds
        self._wall += seconds

    def jump_wall(self, seconds):
        # type: (float) -> None
        """Change only the wall clock, like an NTP step or a manual date change."""
        self._wall += seconds
