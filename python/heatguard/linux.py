"""Read Linux temperature files: thermal zones and hwmon devices.

thermal zones: /sys/class/thermal/thermal_zone<N>/{type,temp}, in millidegrees.
hwmon: /sys/class/hwmon/hwmon<N>/{name,temp<K>_input,temp<K>_label,temp<K>_crit}.
Standard hwmon channels are in millidegrees (kernel ABI); some firmware
channels use another unit, named in the platform profile.
"""

import glob
import os
from typing import Any, Callable, Dict, List, NamedTuple, Optional

# Unit conversions to Celsius. "decikelvin" is the GB10 firmware convention
# (ACPI 2732): the channel reads hundredths of a kelvin, with 0 C = 273.2 K.
UNITS = {
    "millicelsius": lambda raw: raw / 1000.0,
    "decikelvin": lambda raw: raw / 100.0 - 273.2,
}  # type: Dict[str, Callable[[int], float]]


class ZoneRaw(NamedTuple):
    """One thermal zone as read."""

    index: int
    type: str
    raw: Optional[int]


class HwmonRaw(NamedTuple):
    """One hwmon temperature channel as read."""

    device: str  # the device's name file, e.g. "spbm"
    device_index: int  # nth device with that name (several "mlx5" devices)
    channel: str  # e.g. "temp1"
    label: Optional[str]
    raw: Optional[int]
    crit_raw: Optional[int]
    max_raw: Optional[int] = None  # the device's own warning limit, when published (e.g. NVMe WCTEMP)
    path: Optional[str] = None  # the file read, for people: e.g. /sys/class/hwmon/hwmon7/temp1_input


def _read(path):
    # type: (str) -> Optional[str]
    """File text, stripped; None when unreadable."""
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return None


def _int(text):
    # type: (Optional[str]) -> Optional[int]
    """An integer, or None."""
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _natural(path):
    # type: (str) -> int
    """Sort thermal_zone10 after thermal_zone9."""
    digits = "".join(ch for ch in os.path.basename(path) if ch.isdigit())
    return int(digits) if digits else -1


def read_zones(root):
    # type: (str) -> List[ZoneRaw]
    """Every thermal zone under root, in index order."""
    out = []
    for d in sorted(glob.glob(os.path.join(root, "thermal_zone*")), key=_natural):
        out.append(ZoneRaw(_natural(d), (_read(os.path.join(d, "type")) or "").lower(),
                           _int(_read(os.path.join(d, "temp")))))
    return out


def read_hwmon(root):
    # type: (str) -> List[HwmonRaw]
    """Every temperature channel of every hwmon device under root."""
    out, seen = [], {}  # type: List[HwmonRaw], Dict[str, int]
    for d in sorted(glob.glob(os.path.join(root, "hwmon*")), key=_natural):
        name = (_read(os.path.join(d, "name")) or "unknown").lower()
        index = seen.get(name, 0)
        seen[name] = index + 1
        for f in sorted(glob.glob(os.path.join(d, "temp*_input")), key=_natural):
            stem = f[:-len("_input")]
            label = _read(stem + "_label")
            out.append(HwmonRaw(name, index, os.path.basename(stem), label.lower().replace(" ", "_") if label
                                else None, _int(_read(f)), _int(_read(stem + "_crit")), _int(_read(stem + "_max")),
                                f))
    return out


def read_text(path):
    # type: (str) -> Optional[str]
    """Public helper for identity files (DMI, device tree)."""
    text = _read(path)
    return text.rstrip("\x00").strip() if text else None


class PowerRaw(NamedTuple):
    """One hwmon power channel as read (kernel ABI: microwatts)."""

    device: str
    channel: str
    label: Optional[str]
    raw_uw: Optional[int]


def read_hwmon_power(root):
    # type: (str) -> List[PowerRaw]
    """Every power channel of every hwmon device under root."""
    out = []
    for d in sorted(glob.glob(os.path.join(root, "hwmon*")), key=_natural):
        name = (_read(os.path.join(d, "name")) or "unknown").lower()
        for f in sorted(glob.glob(os.path.join(d, "power*_input")), key=_natural):
            stem = f[:-len("_input")]
            label = _read(stem + "_label")
            out.append(PowerRaw(name, os.path.basename(stem), label.lower().replace(" ", "_") if label else None,
                                _int(_read(f))))
    return out


def read_hwmon_extras(root, device):
    # type: (str, str) -> Dict[str, Dict[str, Optional[float]]]
    """Power rails (W), energy counters (J) and plain status files of one hwmon device.

    Kernel ABI units: power*_input in microwatts, energy*_input in microjoules.
    Status files are any other single-number files the profile names (e.g. prochot).
    Empty dictionaries when the device is absent.
    """
    out = {"power_w": {}, "energy_j": {}, "dir": {}}  # type: Dict[str, Dict[str, Any]]
    for d in sorted(glob.glob(os.path.join(root, "hwmon*")), key=_natural):
        if (_read(os.path.join(d, "name")) or "").lower() != device:
            continue
        out["dir"] = {"path": d}
        for kind, scale, key in (("power", 1e6, "power_w"), ("energy", 1e6, "energy_j")):
            for f in sorted(glob.glob(os.path.join(d, kind + "*_input")), key=_natural):
                stem = f[:-len("_input")]
                label = (_read(stem + "_label") or os.path.basename(stem)).lower().replace(" ", "_")
                raw = _int(_read(f))
                out[key][label] = None if raw is None else raw / scale
        break
    return out


def read_status(directory, names):
    # type: (str, List[str]) -> Dict[str, Optional[int]]
    """Single-integer status files in one folder (None when unreadable)."""
    return {n: _int(_read(os.path.join(directory, n))) for n in names}

