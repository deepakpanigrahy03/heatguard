"""Platform profiles, platform identification and the profile sensor source.

A profile is a JSON file shipped by a platform package (e.g. heatguard-gb10).
It says which sensors the platform must have, which ones report the same
point (aliases), their units, how to recognise the machine, and the values the
policy uses, each with its provenance and evidence.

Platform packages register under the entry point group "heatguard.platforms";
each entry is a callable returning {"name": ..., "profile_path": ...}.
"""

import json
import logging
import sys
from typing import Any, Dict, List, Optional, Tuple  # noqa: F401  (Dict used in type comments)

from heatguard.gpu import GpuReader, GpuSample
from heatguard.linux import UNITS, HwmonRaw, read_hwmon, read_hwmon_extras, read_status, read_text, read_zones
from heatguard.sensors import CHIP, COMPONENT, FAILED, FRESH, GPU, INVALID, Reading, SensorSource

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "heatguard.platforms"
VALIDATED, PROVISIONAL, OBSERVE_ONLY = "validated", "provisional", "observe-only"
DMI_PRODUCT = "/sys/class/dmi/id/product_name"
DEVICE_TREE_MODEL = "/proc/device-tree/model"


class ProfileError(ValueError):
    """A profile is missing, malformed, or does not fit this machine."""


def load_profile(path):
    # type: (str) -> Dict[str, Any]
    """Read and check the minimum shape of a profile file."""
    with open(path, "r") as f:
        profile = json.load(f)
    for key in ("platform", "validation_status", "identity", "chip_sensors", "values"):
        if key not in profile:
            raise ProfileError("profile %s has no %r" % (path, key))
    if profile["validation_status"] not in (VALIDATED, PROVISIONAL, OBSERVE_ONLY):
        raise ProfileError("profile %s: unknown validation_status %r" % (path, profile["validation_status"]))
    profile["_path"] = path
    return profile


def discover_platforms():
    # type: () -> Dict[str, str]
    """Installed platform packages: name -> profile path."""
    try:
        from importlib.metadata import entry_points
    except ImportError:  # Python < 3.8 has no importlib.metadata
        return {}
    eps = entry_points()
    group = eps.select(group=ENTRY_POINT_GROUP) if hasattr(eps, "select") else eps.get(ENTRY_POINT_GROUP, [])
    found = {}
    for ep in group:
        try:
            spec = ep.load()()
            found[spec["name"]] = spec["profile_path"]
        except Exception as e:  # a broken plugin must not stop the others
            logger.warning("platform plugin %s failed to load: %s", ep.name, e)
    return found


def machine_facts(gpu_name):
    # type: (Optional[str]) -> Dict[str, Optional[str]]
    """What identification looks at."""
    import platform as pf
    devices = sorted({(h.device or "") for h in read_hwmon("/sys/class/hwmon")}) if sys.platform.startswith(
        "linux") else []
    product = read_text(DMI_PRODUCT)
    if sys.platform == "darwin" and not product:  # e.g. "Mac16,10" (Mac mini M4)
        try:
            import subprocess
            product = subprocess.run(["sysctl", "-n", "hw.model"], capture_output=True, text=True,
                                     timeout=5).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            product = None
    return {"gpu_name": gpu_name, "dmi_product": product,
            "device_tree_model": read_text(DEVICE_TREE_MODEL), "os": sys.platform, "arch": pf.machine(),
            "hwmon_devices": devices}


def _requirements_met(requires, facts):
    # type: (Dict[str, List[str]], Dict[str, Any]) -> bool
    """A profile's "requires": every key must match (os and arch by value, hwmon_devices any present)."""
    for key, allowed in requires.items():
        fact = facts.get(key)
        if key == "hwmon_devices":
            if not set(allowed) & set(fact or []):
                return False
        elif fact not in allowed:
            return False
    return True


def identify(profiles, facts):
    # type: (Dict[str, Dict[str, Any]], Dict[str, Optional[str]]) -> Optional[str]
    """The first platform whose identity matches the GPU name, DMI product or device tree model;
    then the first whose "requires" (os, arch, hwmon devices) all match (x86, macOS)."""
    keys = (("gpu_names", "gpu_name"), ("dmi_product_names", "dmi_product"),
            ("device_tree_models", "device_tree_model"))
    for name, profile in sorted(profiles.items()):
        ident = profile["identity"]
        for list_key, fact_key in keys:
            if facts.get(fact_key) and facts[fact_key] in ident.get(list_key, []):
                return name
    for name, profile in sorted(profiles.items()):
        requires = profile["identity"].get("requires")
        if requires and _requirements_met(requires, facts):
            return name
    return None


class ProfileSensorSource(SensorSource):
    """Chip sensors, components and the GPU, as the profile describes them."""

    def __init__(self, profile, thermal_root, hwmon_root, gpu_reader=None):
        # type: (Dict[str, Any], str, str, Optional[GpuReader]) -> None
        """Roots are injectable for tests; gpu_reader may be None (no GPU)."""
        SensorSource.__init__(self)
        self.profile, self.thermal_root, self.hwmon_root = profile, thermal_root, hwmon_root
        self.chip = profile["chip_sensors"]
        self.gpu_reader = gpu_reader
        self.gpu_last = None  # type: Optional[GpuSample]
        self.extras_last = {}  # type: Dict[str, Any]  # power rails, energy, status (e.g. PROCHOT)
        lo, hi = self.chip.get("valid_range_c", [None, None])
        self.valid_lo, self.valid_hi = lo, hi
        self._hwmon_specs = {h["name"]: h for h in self.chip.get("hwmon", [])}

    def missing_expected(self):
        # type: () -> List[int]
        """Expected zone indexes absent on this machine (checked before protecting)."""
        present = {z.index for z in read_zones(self.thermal_root) if self._zone_wanted(z.type)}
        missing = [i for i in self.chip.get("expected_zones", []) if i not in present]  # type: List[Any]
        devices = {h.device for h in read_hwmon(self.hwmon_root)}
        return missing + ["hwmon %s" % d for d in self.chip.get("expected_hwmon", []) if d not in devices]

    def _zone_wanted(self, zone_type):
        # type: (str) -> bool
        """Zone types the profile reads; "*" means every type."""
        types = self.chip["thermal_zone_types"]
        return "*" in types or zone_type in types

    def _quality(self, value):
        # type: (Optional[float]) -> str
        """failed when unreadable, invalid when outside the valid range."""
        if value is None:
            return FAILED
        if self.valid_lo is not None and not self.valid_lo <= value <= self.valid_hi:
            return INVALID
        return FRESH

    def _zone_readings(self, now):
        # type: (float) -> List[Reading]
        """ACPI zones of the profile's types; each is its own alias group."""
        labels, type_labels = self.chip.get("zone_labels", {}), self.chip.get("zone_type_labels", {})
        out = []
        for z in read_zones(self.thermal_root):
            if not self._zone_wanted(z.type):
                continue
            value = None if z.raw is None else UNITS["millicelsius"](z.raw)
            q = self._quality(value)
            out.append(Reading("zone%d" % z.index, value if q == FRESH else None, q, now,
                               {"raw": z.raw, "unit": "millicelsius", "type": z.type, "value_c": value,
                                "path": "%s/thermal_zone%d/temp" % (self.thermal_root, z.index)},
                               CHIP, "zone%d" % z.index, labels.get(str(z.index)) or type_labels.get(z.type)))
        return out

    def _hwmon_reading(self, h, now):
        # type: (HwmonRaw, float) -> Reading
        """A chip channel (profile names its device) or a component channel."""
        spec = self._hwmon_specs.get(h.device)
        key = h.label or h.channel
        prefix = h.device if h.device_index == 0 else "%s%d" % (h.device, h.device_index)
        name = "%s.%s" % (prefix, key)
        unit = spec["unit"] if spec else "millicelsius"
        value = None if h.raw is None else UNITS[unit](h.raw)
        raw = {"raw": h.raw, "unit": unit, "channel": h.channel, "value_c": value, "path": h.path,
               "device": h.device, "label": h.label}
        if spec is None:
            return self._component(name, value, raw, h, now)
        alias = spec.get("aliases", {}).get(key)
        group = "zone%d" % alias if alias is not None else name
        q = self._quality(value)
        return Reading(name, value if q == FRESH else None, q, now, raw, CHIP, group)

    def _component(self, name, value, raw, h, now):
        # type: (str, Optional[float], Dict[str, Any], HwmonRaw, float) -> Reading
        """A component judged against its own limit: its warning limit (max) when it
        publishes one, otherwise its critical limit (crit). For an NVMe drive, max is
        WCTEMP (where it starts slowing itself down) and crit is CCTEMP."""
        to_c = UNITS["millicelsius"]
        # A device writes a placeholder (e.g. 65535 K, shown as 65261.85 C) for a limit it does not set:
        # only a limit inside the plausible range counts as published.
        max_c = _plausible(None if h.max_raw is None else to_c(h.max_raw))
        crit_c = _plausible(None if h.crit_raw is None else to_c(h.crit_raw))
        limit, source = (max_c, "max") if max_c is not None else (crit_c, "crit" if crit_c is not None else None)
        raw = dict(raw, device=h.device, max_c=max_c, crit_c=crit_c, limit_source=source)
        q = self._quality(value)  # e.g. a laptop's unused channels read 0 C: invalid, not cool
        return Reading(name, value if q == FRESH else None, q, now, raw, COMPONENT, name, None, limit)

    def _extras(self):
        # type: () -> Dict[str, Any]
        """Power, energy and status files from the device the profile names (e.g. spbm)."""
        spec = self.profile.get("extras") or {}
        device = spec.get("device")
        if not device:
            return {}
        found = read_hwmon_extras(self.hwmon_root, device)
        if not found["dir"]:
            return {}
        status = read_status(found["dir"]["path"], list(spec.get("status", {})))
        if not found["power_w"] and not found["energy_j"] and all(v is None for v in status.values()):
            return {}  # the device exists but publishes none of these files
        return {"device": device, "power_w": found["power_w"], "energy_j": found["energy_j"], "status": status}

    def _read(self):
        # type: () -> List[Reading]
        """Zones, hwmon channels (chip or component), then the GPU."""
        import time
        now = time.monotonic()
        ignore = set(self.profile.get("components", {}).get("ignore", []))
        out = self._zone_readings(now)
        out.extend(self._hwmon_reading(h, now) for h in read_hwmon(self.hwmon_root) if h.device not in ignore)
        self.extras_last = self._extras()
        if self.gpu_reader is not None:
            self.gpu_last = self.gpu_reader.read()
            if self.profile.get("nvidia_gpu") == "auto" and self.gpu_last.source == "none":
                return out  # no NVIDIA card on this machine: no GPU row, not a failed sensor
            q = FRESH if self.gpu_last.temp_c is not None else FAILED
            out.append(Reading("gpu.nvml_temp", self.gpu_last.temp_c, q, now,
                               {"source": self.gpu_last.source}, GPU, "gpu.nvml_temp"))
        return out


PLAUSIBLE_LIMIT_C = (1.0, 150.0)  # no real component limit lies outside this range


def _plausible(limit_c):
    # type: (Optional[float]) -> Optional[float]
    """The limit, or None when it is a placeholder outside the plausible range."""
    lo, hi = PLAUSIBLE_LIMIT_C
    return limit_c if limit_c is not None and lo <= limit_c <= hi else None


def profile_values(profile, hwmon_root="/sys/class/hwmon"):
    # type: (Dict[str, Any], str) -> Tuple[Dict[str, Any], Dict[str, str]]
    """Settings from a profile, and the provenance of each.

    A value may be derived from a limit the chip publishes: {"value": fallback,
    "from_limit": {"device", "label", "limit": "crit"|"max", "minus_c"}}. The published
    limit minus minus_c is used when it can be read and is plausible; otherwise the fallback.
    """
    values, provenance = {}, {}
    for key, entry in profile["values"].items():
        values[key] = entry["value"] if isinstance(entry, dict) else entry
        provenance[key] = "profile:%s" % (entry.get("provenance", "unknown") if isinstance(entry, dict) else "unknown")
        rule = entry.get("from_limit") if isinstance(entry, dict) else None
        if rule:
            limit = _published_limit(hwmon_root, rule)
            if limit is not None:
                values[key] = round(limit - rule.get("minus_c", 0.0), 2)
                provenance[key] = "profile:published %s %s %s %.2f C minus %s C" % (
                    rule["device"], rule["label"], rule.get("limit", "crit"), limit, rule.get("minus_c", 0.0))
            else:
                provenance[key] += " (published limit not readable: fallback)"
    return values, provenance


def _published_limit(hwmon_root, rule):
    # type: (str, Dict[str, Any]) -> Optional[float]
    """The max or crit of one hwmon channel, in C, when present and plausible."""
    for h in read_hwmon(hwmon_root):
        if h.device == rule["device"] and (h.label or h.channel) == rule["label"]:
            raw = h.crit_raw if rule.get("limit", "crit") == "crit" else h.max_raw
            return _plausible(None if raw is None else UNITS["millicelsius"](raw))
    return None


def find_profile(name, profile_path):
    # type: (Optional[str], Optional[str]) -> Optional[str]
    """An explicit path wins; otherwise the installed platform with that name."""
    if profile_path:
        return profile_path
    if not name:
        return None
    path = discover_platforms().get(name)
    if path is None:
        raise ProfileError("platform %r is not installed (pip install heatguard-%s)" % (name, name))
    return path


def resolve_auto(gpu_timeout_s):
    # type: (float) -> Tuple[Optional[str], Dict[str, Optional[str]]]
    """Identify this machine among the installed platforms."""
    profiles = {}
    for name, path in discover_platforms().items():
        try:
            profiles[name] = load_profile(path)
        except (OSError, ValueError) as e:
            logger.warning("profile for %s unreadable: %s", name, e)
    facts = machine_facts(GpuReader(gpu_timeout_s).read().name if profiles else None)
    name = identify(profiles, facts)
    return (profiles[name]["_path"] if name else None), facts

