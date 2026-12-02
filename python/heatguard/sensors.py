"""Sensor interface used by the watchdog.

Step 1 keeps this small: read() returns readings, hottest() returns the
highest fresh one. The full reading model, backends and profiles come later;
until then a temporary adapter supplies real readings.
"""

import importlib
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

FRESH = "fresh"
STALE = "stale"
INVALID = "invalid"
FAILED = "failed"
UNAVAILABLE = "unavailable"

CHIP = "chip"
COMPONENT = "component"
GPU = "gpu"


@dataclass
class Reading(object):
    """One sensor value; temp_c is None unless quality is fresh."""

    sensor: str
    temp_c: Optional[float]
    quality: str
    mono: float
    raw: Optional[Dict[str, Any]] = None
    kind: str = "chip"  # "chip" decides; "component" has its own limit; "gpu" is recorded only
    group: Optional[str] = None  # alias group: sensors reporting the same physical point
    label: Optional[str] = None  # human name, e.g. "package max"
    limit_c: Optional[float] = None  # a component's own critical limit, when published


class SensorSource(ABC):
    """Anything that can report temperatures."""

    def __init__(self):
        # type: () -> None
        """Keeps the last read so hottest() needs no second hardware access."""
        self._last = []  # type: List[Reading]

    @abstractmethod
    def _read(self):
        # type: () -> List[Reading]
        """Backend-specific read; may raise, the caller treats that as a failure."""

    def read(self):
        # type: () -> List[Reading]
        """Read every sensor and remember the result."""
        self._last = self._read()
        return list(self._last)

    def hottest(self):
        # type: () -> Optional[Reading]
        """Highest fresh chip reading from the last read; None when there is none."""
        fresh = [r for r in self._last if r.quality == FRESH and r.temp_c is not None and r.kind == CHIP]
        return max(fresh, key=lambda r: r.temp_c) if fresh else None


class FakeSensorSource(SensorSource):
    """Test source: set a temperature, a failure or an exception."""

    def __init__(self, options=None):
        # type: (Optional[Dict[str, Any]]) -> None
        """options may give "sensors" (names) and "temp_c" (start value)."""
        SensorSource.__init__(self)
        options = options or {}
        self.names = list(options.get("sensors", ["fake0"]))
        self.temp_c = options.get("temp_c")
        self.quality = FRESH
        self.raise_error = None  # type: Optional[Exception]
        self.clock = None  # set by tests that need reading times

    def _read(self):
        # type: () -> List[Reading]
        """All sensors report the same value and quality."""
        if self.raise_error is not None:
            raise self.raise_error
        mono = self.clock.monotonic() if self.clock else 0.0
        value = self.temp_c if self.quality == FRESH else None
        return [Reading(n, value, self.quality, mono) for n in self.names]


class FileSensorSource(SensorSource):
    """One sensor whose value is the number in a text file.

    Used for acceptance tests on a real machine without real heat: write a
    temperature to the file, or delete it to make the sensor unreadable.
    """

    def __init__(self, options):
        # type: (Dict[str, Any]) -> None
        """options: path (required), sensor (name, defaults to the file name)."""
        SensorSource.__init__(self)
        self.path = options["path"]
        self.name = options.get("sensor") or self.path

    def _read(self):
        # type: () -> List[Reading]
        """Missing or unreadable file: failed; not a number: invalid."""
        now = time.monotonic()
        try:
            with open(self.path, "r") as f:
                text = f.read().strip()
        except OSError:
            return [Reading(self.name, None, FAILED, now)]
        try:
            return [Reading(self.name, float(text), FRESH, now)]
        except ValueError:
            return [Reading(self.name, None, INVALID, now, {"text": text[:50]})]


def load_source(dotted, options, extra_path=None):
    # type: (str, Dict[str, Any]) -> SensorSource
    """
    Build a source from "module:Class".

    Loading by name keeps heatguard free of any import of the host
    application: an adapter lives outside the package and is named in settings.
    """
    if ":" not in dotted:
        raise ValueError("sensor_source must look like module:Class, got %r" % dotted)
    if extra_path and extra_path not in sys.path:
        sys.path.insert(0, extra_path)  # folder holding an adapter outside the package
    module_name, class_name = dotted.split(":", 1)
    cls = getattr(importlib.import_module(module_name), class_name)
    source = cls(options)
    if not isinstance(source, SensorSource):
        raise TypeError("%s is not a SensorSource" % dotted)
    return source
