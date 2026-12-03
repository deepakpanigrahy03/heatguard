"""Build the watchdog's parts from settings: sensors, GPU and power readers,
the idle verifier, and the protection check against the platform profile.
"""

import logging
from typing import Any, Dict, Optional, Tuple

from heatguard.gpu import GpuReader, PowerReader
from heatguard.idle import EngineCheck, HardwareIdleVerifier, IdleVerifier, PlaceholderIdleVerifier
from heatguard.profiles import OBSERVE_ONLY, PROVISIONAL, ProfileSensorSource
from heatguard.sensors import SensorSource, load_source

logger = logging.getLogger(__name__)


def build_sensors(s):
    # type: (Dict[str, Any]) -> Tuple[SensorSource, GpuReader]
    """An operator-named source wins; otherwise the platform profile's sensors."""
    gpu = GpuReader(s["gpu_query_timeout_s"])
    if s["sensor_source"]:
        return load_source(s["sensor_source"], s["sensor_source_options"], s["sensor_source_path"]), gpu
    profile = s["_profile"]
    if profile.get("sensor_backend") == "macos_pressure":
        from heatguard.macos import MacPressureSource
        return MacPressureSource(profile), gpu
    gpu_for_sensors = gpu if profile.get("nvidia_gpu", True) else None  # no NVIDIA GPU: no GPU row
    return ProfileSensorSource(profile, s["thermal_root"], s["hwmon_root"], gpu_for_sensors), gpu


def build_power(s, gpu):
    # type: (Dict[str, Any], GpuReader) -> PowerReader
    """The power figure for the floor and the idle check (the same source for both).

    "cpu": CPU utilisation and package power (machines without an NVIDIA GPU)."""
    if s["idle_power_source"] == "cpu":
        from heatguard.cpu import CpuReader
        return CpuReader()
    return PowerReader(s["idle_power_source"], gpu, s["hwmon_root"])


def build_verifier(s, power):
    # type: (Dict[str, Any], PowerReader) -> IdleVerifier
    """Hardware verification (design A5), or the placeholder for tests."""
    if s["idle_verifier"] == "placeholder":
        return PlaceholderIdleVerifier(s["idle_placeholder_wait_s"])
    engine = None
    if s["engine_check_url"]:
        engine = EngineCheck(s["engine_check_url"], s["engine_check_metrics"], s["engine_check_timeout_s"])
    if s["idle_power_w"] is None and s["start_mode"] == "fixed" and s["idle_power_source"] != "cpu":
        logger.warning("no idle_power_w and no floor measurement: stops will pause (idle cannot be verified)")
    return HardwareIdleVerifier(power, s["idle_power_w"], s["idle_power_band_w"], s["idle_util_max_pct"],
                                s["idle_hold_s"], s["idle_timeout_s"], engine,
                                power_required=s["idle_power_source"] != "cpu")


def protection_refusal(s, sensors):
    # type: (Dict[str, Any], SensorSource) -> Optional[str]
    """Why this machine may not be protected; None when it may (fail closed)."""
    if s["sensor_source"]:
        return None  # an operator-named source (tests, custom sensors) is the operator's responsibility
    profile = s["_profile"]
    if profile is None:
        return "unknown machine: no installed platform profile matches it (see heatguard probe)"
    status = profile["validation_status"]
    if status == OBSERVE_ONLY:
        return "profile %s is observe-only: it records, it never protects" % profile["platform"]
    if status == PROVISIONAL and not s["allow_provisional"]:
        return ("profile %s is provisional (values not yet validated on this platform): "
                "set allow_provisional to true to protect with it" % profile["platform"])
    missing = sensors.missing_expected() if hasattr(sensors, "missing_expected") else []
    if missing and profile["chip_sensors"].get("missing_policy", "refuse") == "refuse":
        return "expected sensors missing on this machine: %s" % ", ".join(
            "thermal zone %s" % m if isinstance(m, int) else str(m) for m in missing)
    return None
