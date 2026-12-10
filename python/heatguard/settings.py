"""Settings for the watchdog.

Order of precedence (later wins): packaged defaults, a settings file (JSON, or
YAML when PyYAML is installed), environment variables named HEATGUARD_<KEY>,
then command-line overrides given as key=value. No threshold lives in code:
thermal values have no default at all, so a watchdog without a settings file
refuses to start (fail closed).
"""

import json
import logging
import os
import tempfile
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

ENV_PREFIX = "HEATGUARD_"

# Keys that must be set (by a platform profile or the operator); missing means refuse.
REQUIRED_KEYS = (
    "sensor_loss_s", "start_hold_s", "stop_c", "stop_hits", "resume_max_c", "resume_hold_s",
    "escalation_stops", "escalation_window_s", "restart_ceiling",
)
REQUIRED_BY_MODE = {"fixed": ("start_max_c",), "floor": ("start_cap_c", "floor_max_c")}
POSITIVE_KEYS = (
    "tick_s", "log_every_s", "sensor_loss_s", "start_hold_s", "resume_hold_s",
    "escalation_window_s", "stop_grace_s", "idle_placeholder_wait_s",
    "scope_ready_timeout_s", "keeper_stale_s", "keeper_poll_s", "heartbeat_stale_s",
    "floor_window_s", "floor_max_slope_c_per_min", "floor_timeout_s", "rate_window_s",
    "idle_hold_s", "idle_timeout_s", "gpu_query_timeout_s", "engine_check_timeout_s", "alias_tolerance_c",
    "warn_margin_c", "warn_rearm_s", "fast_tick_s", "fast_within_c", "memory_floor_gb",
    "memory_safe_total_gb", "memory_max_weights_gb",
)
NON_NEGATIVE_KEYS = ("clock_check_util_pct", "floor_settle_s", "floor_margin_c", "component_margin_c",
                     "idle_power_band_w", "idle_util_max_pct")
INTEGER_KEYS = ("memory_floor_hits", "stop_hits", "escalation_stops", "restart_ceiling", "floor_min_points", "rate_min_points")
CHOICES = {
    "fans": ("auto", "none"),
    "use_systemd_scope": ("auto", "always", "never"),
    "recovery_on_survivor": ("stop",),  # adopt is not offered: see the release notes
    "start_mode": ("fixed", "floor"),
    "idle_verifier": ("hardware", "placeholder"),
}


class SettingsError(ValueError):
    """A settings value is missing, unknown or out of range."""


def _defaults():
    # type: () -> Dict[str, Any]
    """Packaged defaults, read from the JSON file shipped with the package."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "defaults.json")
    with open(path, "r") as f:
        return json.load(f)


def _load_file(path):
    # type: (str) -> Dict[str, Any]
    """Read a settings file; YAML only when PyYAML is importable."""
    with open(path, "r") as f:
        text = f.read()
    if not path.endswith((".yaml", ".yml")):
        return json.loads(text) or {}
    try:
        import yaml  # optional dependency: A-LEMS installs it, standalone may not
    except ImportError:
        raise SettingsError("YAML settings need PyYAML; use a .json file instead")
    return yaml.safe_load(text) or {}


def _parse_value(text):
    # type: (str) -> Any
    """Environment and command-line values arrive as text; JSON when it parses."""
    try:
        return json.loads(text)
    except ValueError:
        return text  # plain strings such as paths or module names


def _merge(target, source, origin):
    # type: (Dict[str, Any], Mapping[str, Any], str) -> None
    """Copy known keys; an unknown key is a typo and stops the start."""
    for key, value in source.items():
        if key not in target:
            raise SettingsError("unknown setting %r from %s" % (key, origin))
        target[key] = value


def _user_layer(path, env, overrides, known):
    # type: (Optional[str], Mapping[str, str], Optional[List[str]], Dict[str, Any]) -> Dict[str, Any]
    """Operator values from file, environment and command line (later wins)."""
    user = {}  # type: Dict[str, Any]
    probe = dict(known)  # unknown-key checks against the full key set
    if path:
        _merge(probe, _load_file(path), path)
        user.update({k: v for k, v in _load_file(path).items()})
    from_env = {k[len(ENV_PREFIX):].lower(): _parse_value(v)
                for k, v in env.items() if k.startswith(ENV_PREFIX)}
    _merge(probe, from_env, "environment")
    user.update(from_env)
    for item in overrides or []:
        if "=" not in item:
            raise SettingsError("override %r is not key=value" % item)
        key, value = item.split("=", 1)
        _merge(probe, {key.strip(): _parse_value(value)}, "command line")
        user[key.strip()] = _parse_value(value)
    return user


def _profile_layer(user, defaults):
    # type: (Dict[str, Any], Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str], Optional[Dict[str, Any]]]
    """Values from the platform profile, when a platform is named or detected."""
    platform = user.get("platform", defaults["platform"])
    path = user.get("profile_path", defaults["profile_path"])
    if not platform and not path:
        return {}, {}, None
    from heatguard import profiles  # imported here: only needed when a platform is used
    try:
        if platform == "auto" and not path:
            path, _facts = profiles.resolve_auto(user.get("gpu_query_timeout_s", defaults["gpu_query_timeout_s"]))
            if path is None:
                # Unknown machine: the generic observe-only profile, so probe and recording
                # still work and protection refuses (fail closed).
                path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "generic.json")
        profile = profiles.load_profile(profiles.find_profile(None if platform == "auto" else platform, path))
    except (OSError, ValueError) as e:
        raise SettingsError("platform profile: %s" % e)
    values, provenance = profiles.profile_values(profile, user.get("hwmon_root", defaults["hwmon_root"]))
    for key in values:
        if key not in defaults:
            raise SettingsError("profile %s sets unknown setting %r" % (profile["_path"], key))
    return values, provenance, profile


def load_settings(path=None, env=None, overrides=None):
    # type: (Optional[str], Optional[Mapping[str, str]], Optional[List[str]]) -> Dict[str, Any]
    """
    Build and validate the settings.

    Layers, later wins: packaged defaults, the platform profile (when a platform
    is named or detected), the settings file, the environment, the command line.
    The provenance of every value is kept in settings["_provenance"].

    Args:
        path: optional settings file.
        env: environment mapping (os.environ when None).
        overrides: list of "key=value" strings from the command line.

    Returns:
        The validated settings, with paths resolved and "_profile" set when a profile applies.
    """
    defaults = _defaults()
    env = os.environ if env is None else env
    user = _user_layer(path, env, overrides, defaults)
    values, provenance, profile = _profile_layer(user, defaults)
    settings = dict(defaults)
    settings.update(values)
    settings.update(user)
    settings["_provenance"] = {k: ("operator" if k in user else provenance.get(k, "default")) for k in defaults}
    settings["_profile"] = profile
    validate(settings)
    _resolve_paths(settings, env)
    return settings


def validate(s):
    # type: (Dict[str, Any]) -> None
    """Check presence, types, ranges and the ordering of the thermal levels."""
    for key, allowed in CHOICES.items():
        if s[key] not in allowed:
            raise SettingsError("%s must be one of %s, got %r" % (key, allowed, s[key]))
    if not s.get("sensor_source") and not s.get("_profile"):
        raise SettingsError("required settings not set: sensor_source (or a known platform)")
    profile = s.get("_profile")
    if profile and profile["validation_status"] == "observe-only" and not s.get("sensor_source"):
        _check_numbers(s)
        return  # records only: thermal values are not needed and protection refuses
    needed = REQUIRED_KEYS + REQUIRED_BY_MODE[s["start_mode"]]
    missing = [k for k in needed if s.get(k) is None]
    if missing:
        raise SettingsError("required settings not set: %s" % ", ".join(missing))
    _check_numbers(s)
    # Start must sit at or below resume, and resume below stop; otherwise the watchdog
    # could restart work at a temperature that already counts as too hot.
    if s["after_heat_stop"] not in ("restart", "return"):
        raise SettingsError("after_heat_stop must be 'restart' (cool and restart here) or 'return' (end; the caller "
                            "cools and restarts)")
    _check_forecast(s.get("forecast"))
    if s["hard_ceiling_c"] is not None and not s["hard_ceiling_c"] > s["stop_c"]:
        raise SettingsError("need hard_ceiling_c > stop_c (the ceiling stops at once, above the held stop level)")
    if s["start_mode"] == "fixed" and not s["start_max_c"] <= s["resume_max_c"] < s["stop_c"]:
        raise SettingsError("need start_max_c <= resume_max_c < stop_c")
    if s["start_mode"] == "floor" and not (s["resume_max_c"] < s["stop_c"] and s["start_cap_c"] < s["stop_c"]
                                           and s["floor_max_c"] <= s["start_cap_c"]):
        raise SettingsError("need resume_max_c < stop_c, start_cap_c < stop_c and floor_max_c <= start_cap_c")
    # The keeper must not mistake one slow watchdog tick for a dead watchdog.
    if s["fast_tick_s"] is not None and s["fast_tick_s"] > s["tick_s"]:
        raise SettingsError("fast_tick_s must not be longer than tick_s (it is the faster reading near the stop level)")
    if s["keeper_stale_s"] <= s["tick_s"]:
        raise SettingsError("keeper_stale_s must be longer than tick_s")


def _check_forecast(f):
    # type: (Any) -> None
    """forecast: null, or the fitted formula with every key (heatguard.insight.FORECAST_KEYS)."""
    if f is None:
        return
    from heatguard.insight import FORECAST_KEYS
    if not isinstance(f, dict) or sorted(f) != sorted(FORECAST_KEYS):
        raise SettingsError("forecast must be null or have exactly the keys %s" % ", ".join(FORECAST_KEYS))
    for key in FORECAST_KEYS[:-1]:
        if not isinstance(f[key], (int, float)) or isinstance(f[key], bool):
            raise SettingsError("forecast.%s must be a number" % key)
    if f["tau_s"] <= 0 or f["horizon_s"] <= 0:
        raise SettingsError("forecast.tau_s and forecast.horizon_s must be positive")


def _check_numbers(s):
    # type: (Dict[str, Any]) -> None
    """Types and signs of the numeric settings."""
    for key in POSITIVE_KEYS:
        if s[key] is None:
            continue  # presence is checked separately
        if not isinstance(s[key], (int, float)) or isinstance(s[key], bool) or s[key] <= 0:
            raise SettingsError("%s must be a positive number, got %r" % (key, s[key]))
    for key in NON_NEGATIVE_KEYS:
        if not isinstance(s[key], (int, float)) or isinstance(s[key], bool) or s[key] < 0:
            raise SettingsError("%s must be a number >= 0, got %r" % (key, s[key]))
    for key in INTEGER_KEYS:
        if s[key] is None:
            continue
        if not isinstance(s[key], int) or isinstance(s[key], bool) or s[key] < 1:
            raise SettingsError("%s must be a whole number >= 1, got %r" % (key, s[key]))
    if s["rate_rule_enabled"] and s["rate_stop_delay_s"] is None:
        raise SettingsError("rate_rule_enabled needs rate_stop_delay_s (from calibration)")


def _resolve_paths(s, env):
    # type: (Dict[str, Any], Mapping[str, str]) -> None
    """State files go on disk (survive reboot); heartbeat and requests go in /run."""
    if not s["state_dir"]:
        base = env.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
        s["state_dir"] = os.path.join(base, "heatguard")
    if not s["lock_path"]:
        # One lock per machine: /run/lock on Linux (cleared at boot), the temp folder elsewhere.
        shared = "/run/lock"
        folder = shared if os.path.isdir(shared) and os.access(shared, os.W_OK) else tempfile.gettempdir()
        s["lock_path"] = os.path.join(folder, "heatguard.lock")
    if not s["run_dir"]:
        user_run = env.get("XDG_RUNTIME_DIR")
        s["run_dir"] = os.path.join(user_run, "heatguard") if user_run else os.path.join(s["state_dir"], "run")
