"""Temporary sensor adapter over the A-LEMS sensor_limit reader.

This file is deliberately outside the heatguard package: heatguard never
imports A-LEMS. The watchdog loads this class by name from settings:

  "sensor_source": "alems_sensor_limit:AlemsSensorLimitSource",
  "sensor_source_options": {"repo_root": "<A-LEMS checkout>",
                            "settings_file": "config/app_settings.yaml"}

It reads the (sensor, temperature, raw) list from SensorLimitSource._sensors()
rather than read(), because read() returns headroom against the configured
limit, not temperatures. The valid range comes from the same A-LEMS block, so
both see the same sensors as invalid. It is replaced by the library's own
sensor backends in a later step.
"""

import os
import sys
import time
from typing import Any, Dict, List

from heatguard.sensors import FAILED, FRESH, INVALID, Reading, SensorSource


def _load_block(repo_root, settings_file):
    # type: (str, str) -> Dict[str, Any]
    """The safety.thermal.sensor_limit block, validated by A-LEMS's own loader."""
    import yaml  # A-LEMS depends on PyYAML
    from core.safety.sensor_limit import load_sensor_limit
    with open(os.path.join(repo_root, settings_file), "r") as f:
        full = yaml.safe_load(f)
    return load_sensor_limit(full["safety"]["thermal"]["sensor_limit"])


class AlemsSensorLimitSource(SensorSource):
    """Every ACPI zone and named hwmon channel, in Celsius, with quality."""

    def __init__(self, options):
        # type: (Dict[str, Any]) -> None
        """options: repo_root (required), settings_file (required)."""
        SensorSource.__init__(self)
        repo_root = options["repo_root"]
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)  # make "core" importable from the checkout
        from core.safety.sensor_limit import SensorLimitSource
        self.cfg = _load_block(repo_root, options["settings_file"])
        # Constructed directly, not via build(): build() returns None when the
        # hwmon device is absent, which would hide the ACPI zones from the watchdog.
        self._src = SensorLimitSource(self.cfg)

    def _read(self):
        # type: () -> List[Reading]
        """Convert each (component, temp, raw) into a Reading."""
        lo, hi = self.cfg["valid_min_c"], self.cfg["valid_max_c"]
        now = time.monotonic()
        out = []
        for comp, temp, raw in self._src._sensors():
            if temp is None:
                out.append(Reading(comp, None, FAILED, now, raw))
            elif not lo <= temp <= hi:
                out.append(Reading(comp, None, INVALID, now, dict(raw, temp_c=temp)))
            else:
                out.append(Reading(comp, float(temp), FRESH, now, raw))
        return out
