"""Runner heartbeat monitor: detects a supervising runner that has died.

The runner rewrites runner_heartbeat.json with a counter that changes on every write. The
watchdog judges freshness on its own monotonic clock by watching for a change, never by
trusting a time written by the runner, so a clock jump or a briefly blocked writer cannot
fool it: the limit must pass with no update at all.

Once stale, the monitor stays tripped: the watchdog stops the workload, verifies idle and
enters PAUSED_ALERT, and it never resumes because the heartbeat comes back. Only an operator
resume calls reset().
"""

import os
from typing import Any, Optional

from heatguard.statefile import read_json

DEFAULT_LIMIT_S = 60.0   # configurable per machine profile

FRESH, STALE, ABSENT = "fresh", "stale", "absent"


class RunnerHeartbeatMonitor(object):
    """Change-based freshness of one heartbeat file."""

    def __init__(self, path, limit_s=DEFAULT_LIMIT_S):
        # type: (str, float) -> None
        self.path, self.limit_s = path, float(limit_s)
        self.last_value = None  # type: Any
        self.last_change_mono = None  # type: Optional[float]
        self.tripped = False

    def check(self, now_mono):
        # type: (float) -> str
        """FRESH, STALE (latched) or ABSENT (no runner has written yet)."""
        if self.tripped:
            return STALE
        try:
            data = read_json(self.path) if os.path.exists(self.path) else None
        except Exception:
            data = None   # unreadable mid-write: treated as no change, never as fresh
        value = (data or {}).get("counter")
        if value is None and self.last_change_mono is None:
            return ABSENT
        if value is None:
            value = self.last_value   # a failed read is not an update
        if value != self.last_value:
            self.last_value, self.last_change_mono = value, now_mono
            return FRESH
        if now_mono - self.last_change_mono > self.limit_s:
            self.tripped = True
            return STALE
        return FRESH

    def reset(self):
        # type: () -> None
        """Operator resume only: forget the stale runner and wait for a new one."""
        self.tripped, self.last_value, self.last_change_mono = False, None, None
