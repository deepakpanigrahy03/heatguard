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
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

ENV_PREFIX = "HEATGUARD_"

# Keys that must be set by the operator; a missing one means protection refuses.
REQUIRED_KEYS = (
    "sensor_source", "sensor_loss_s", "start_max_c", "start_hold_s", "stop_c",
    "stop_hits", "resume_max_c", "resume_hold_s", "escalation_stops",
    "escalation_window_s", "restart_ceiling",
)
POSITIVE_KEYS = (
    "tick_s", "log_every_s", "sensor_loss_s", "start_hold_s", "resume_hold_s",
    "escalation_window_s", "stop_grace_s", "idle_placeholder_wait_s",
    "scope_ready_timeout_s", "keeper_stale_s", "keeper_poll_s", "heartbeat_stale_s",
)
INTEGER_KEYS = ("stop_hits", "escalation_stops", "restart_ceiling")
CHOICES = {
    "use_systemd_scope": ("auto", "always", "never"),
    "recovery_on_survivor": ("stop",),  # adopt is not offered: see the step notes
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


def load_settings(path=None, env=None, overrides=None):
    # type: (Optional[str], Optional[Mapping[str, str]], Optional[List[str]]) -> Dict[str, Any]
    """
    Build and validate the settings.

    Args:
        path: optional settings file.
        env: environment mapping (os.environ when None).
        overrides: list of "key=value" strings from the command line.

    Returns:
        The validated settings dictionary, with paths resolved.
    """
    settings = _defaults()
    if path:
        _merge(settings, _load_file(path), path)
    env = os.environ if env is None else env
    from_env = {k[len(ENV_PREFIX):].lower(): _parse_value(v)
                for k, v in env.items() if k.startswith(ENV_PREFIX)}
    _merge(settings, from_env, "environment")
    for item in overrides or []:
        if "=" not in item:
            raise SettingsError("override %r is not key=value" % item)
        key, value = item.split("=", 1)
        _merge(settings, {key.strip(): _parse_value(value)}, "command line")
    validate(settings)
    _resolve_paths(settings, env)
    return settings


def validate(s):
    # type: (Dict[str, Any]) -> None
    """Check presence, types, ranges and the ordering of the thermal levels."""
    missing = [k for k in REQUIRED_KEYS if s.get(k) is None]
    if missing:
        raise SettingsError("required settings not set: %s" % ", ".join(missing))
    for key in POSITIVE_KEYS:
        if not isinstance(s[key], (int, float)) or s[key] <= 0:
            raise SettingsError("%s must be a positive number, got %r" % (key, s[key]))
    for key in INTEGER_KEYS:
        if not isinstance(s[key], int) or isinstance(s[key], bool) or s[key] < 1:
            raise SettingsError("%s must be a whole number >= 1, got %r" % (key, s[key]))
    for key, allowed in CHOICES.items():
        if s[key] not in allowed:
            raise SettingsError("%s must be one of %s, got %r" % (key, allowed, s[key]))
    # Start must sit below resume, and resume below stop; otherwise the watchdog
    # could restart work at a temperature that already counts as too hot.
    if not s["start_max_c"] <= s["resume_max_c"] < s["stop_c"]:
        raise SettingsError("need start_max_c <= resume_max_c < stop_c")
    # The keeper must not mistake one slow watchdog tick for a dead watchdog.
    if s["keeper_stale_s"] <= s["tick_s"]:
        raise SettingsError("keeper_stale_s must be longer than tick_s")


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
