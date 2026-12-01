"""Idle verification: confirm the heat source has really stopped.

Step 1 provides the interface and a placeholder. The placeholder waits and
then reports "idle not verified"; a placeholder result never counts as
verified. Real, workload-aware verification arrives in the next step.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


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
