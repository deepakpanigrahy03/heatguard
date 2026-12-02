"""Idle verification: confirm the heat source has really stopped.

Step 1 provides the interface and a placeholder. The placeholder waits and
then reports "idle not verified"; a placeholder result never counts as
verified. Real, workload-aware verification arrives in the next step.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple


@dataclass
class IdleResult(object):
    """Outcome of verification."""

    verified: bool
    note: str


class IdleVerifier(ABC):
    """Non-blocking: start() once, then poll() every tick."""

    @abstractmethod
    def start(self, now_mono):
        # type: (float) -> None
        """Begin verification at monotonic time now_mono."""

    @abstractmethod
    def poll(self, now_mono):
        # type: (float) -> Optional[IdleResult]
        """None while still checking; the result when finished."""


class PlaceholderIdleVerifier(IdleVerifier):
    """Waits wait_s, then always reports that idle was not verified."""

    NOTE = "idle not verified"

    def __init__(self, wait_s):
        # type: (float) -> None
        """wait_s comes from settings (idle_placeholder_wait_s)."""
        self.wait_s = wait_s
        self._started = None  # type: Optional[float]

    def start(self, now_mono):
        # type: (float) -> None
        """Remember when the wait began."""
        self._started = now_mono

    def poll(self, now_mono):
        # type: (float) -> Optional[IdleResult]
        """Unverified result once the wait has passed."""
        if self._started is None or now_mono - self._started < self.wait_s:
            return None
        return IdleResult(verified=False, note=self.NOTE)


class EngineCheck(object):
    """Optional extra: counters on a server's Prometheus metrics page must all read 0.

    Works for any server that publishes such a page (vLLM, SGLang). Never
    required: an unreachable page gives a note and the hardware decides.
    """

    def __init__(self, url, metrics, timeout_s):
        # type: (str, List[str], float) -> None
        """url of the metrics page; metrics = counter names, e.g. vllm:num_requests_running."""
        self.url, self.metrics, self.timeout_s = url, list(metrics), timeout_s

    def busy(self):
        # type: () -> Tuple[Optional[bool], str]
        """(True, why) when work remains; (False, "") when all zero; (None, note) when unreachable."""
        import urllib.request
        try:
            with urllib.request.urlopen(self.url, timeout=self.timeout_s) as resp:
                text = resp.read().decode("utf-8", "replace")
        except Exception as e:  # any network or HTTP problem: not available
            return None, "engine check unavailable (%s)" % e
        totals = {m: 0.0 for m in self.metrics}
        for line in text.splitlines():
            name = line.split("{", 1)[0].split(" ", 1)[0]
            if name in totals and not line.startswith("#"):
                totals[name] += _metric_value(line)
        work = {m: v for m, v in totals.items() if v > 0}
        return (True, "server still busy: %s" % work) if work else (False, "")


def _metric_value(line):
    # type: (str) -> float
    """The number after the labels; malformed lines count as 0."""
    try:
        return float(line.rsplit(" ", 1)[-1])
    except ValueError:
        return 0.0


class HardwareIdleVerifier(IdleVerifier):
    """Idle verified from hardware (design A5), independent of the model server.

    GPU power within idle_power_w + band_w and GPU utilisation at or below
    util_max_pct, continuously for hold_s, within timeout_s. The workload's
    processes are already gone when verification starts (the watchdog checks).
    """

    def __init__(self, power_reader, idle_power_w, band_w, util_max_pct, hold_s, timeout_s, engine=None,
                 power_required=True):
        # type: (Any, Optional[float], float, float, float, float, Optional[EngineCheck], bool) -> None
        """idle_power_w may be None until the floor measurement supplies it.

        power_required False (CPU machines): power is checked only when both the reading and
        the reference exist; otherwise utilisation alone decides, and the note says so."""
        self.power_required = power_required
        self.power, self.idle_power_w, self.band_w = power_reader, idle_power_w, band_w
        self.util_max_pct, self.hold_s, self.timeout_s, self.engine = util_max_pct, hold_s, timeout_s, engine
        self._started = None  # type: Optional[float]
        self._ok_since = None  # type: Optional[float]
        self._last = ""

    def start(self, now_mono):
        # type: (float) -> None
        """Begin; the hold starts from zero."""
        self._started, self._ok_since, self._last = now_mono, None, ""

    def _quiet(self):
        # type: () -> Tuple[bool, str]
        """One check of power, utilisation and the optional engine counters."""
        what = "CPU" if not self.power_required else "GPU"
        if self.idle_power_w is None and self.power_required:
            return False, "no loaded-idle power reference"
        s = self.power.read()
        if s.power_w is None and self.power_required:
            return False, "GPU power unavailable"
        if not self.power_required and s.util_pct is None:
            return False, "CPU utilisation unavailable"
        if s.power_w is not None and self.idle_power_w is not None and s.power_w > self.idle_power_w + self.band_w:
            return False, "%s power %.1f W above idle %.1f W + %.1f W" % (what, s.power_w, self.idle_power_w,
                                                                         self.band_w)
        if s.util_pct is not None and s.util_pct > self.util_max_pct:
            return False, "%s utilisation %.0f %% above %.0f %%" % (what, s.util_pct, self.util_max_pct)
        if self.engine is not None:
            busy, why = self.engine.busy()
            if busy:
                return False, why
        power = "n/a (utilisation only)" if s.power_w is None or self.idle_power_w is None else "%.1f W" % s.power_w
        return True, "power %s, utilisation %s" % (power if not self.power_required else "%.1f W" % s.power_w,
                                                   "n/a" if s.util_pct is None else "%.0f %%" % s.util_pct)

    def poll(self, now_mono):
        # type: (float) -> Optional[IdleResult]
        """Verified after hold_s of quiet; not verified at timeout_s."""
        if self._started is None:
            return None
        quiet, why = self._quiet()
        self._last = why
        if not quiet:
            self._ok_since = None  # any break restarts the hold
        elif self._ok_since is None:
            self._ok_since = now_mono
        if quiet and now_mono - self._ok_since >= self.hold_s:
            return IdleResult(True, "idle verified: " + why)
        if now_mono - self._started >= self.timeout_s:
            return IdleResult(False, "idle not verified in %.0f s: %s" % (self.timeout_s, why))
        return None
