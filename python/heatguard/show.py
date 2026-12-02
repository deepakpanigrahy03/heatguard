"""`heatguard show`: every sensor in a table, like nvidia-smi, with what each one means.

Each row gives the sensor's heatguard name, the file it is read from (the
machine name), what it measures in plain words, its temperature, and its role:
decides, judged against its own limit, recorded only, or ignored (and why).
"""

from typing import Any, Dict, List, Optional

from heatguard.sensors import CHIP, COMPONENT, FRESH, GPU, Reading

# Plain meanings of common Linux hwmon device names (matched by prefix).
DEVICE_MEANINGS = [
    ("nvme", "SSD"), ("drivetemp", "disk drive"), ("mlx5", "network port (ConnectX)"),
    ("mt79", "Wi-Fi chip"), ("iwlwifi", "Wi-Fi chip"), ("coretemp", "CPU core sensor"),
    ("k10temp", "CPU sensor (AMD)"), ("amdgpu", "GPU (AMD)"), ("acpitz", "kernel"),
    ("spbm", "firmware"), ("acpi_fan", "fan"),
]
CHANNEL_MEANINGS = {"composite": "whole-drive temperature", "sensor_1": "sensor 1",
                    "sensor_2": "sensor 2", "asic": "chip"}


def device_meaning(device):
    # type: (Optional[str]) -> str
    """Plain meaning of a hwmon device name, or the name itself."""
    for prefix, meaning in DEVICE_MEANINGS:
        if device and device.startswith(prefix):
            return meaning
    return device or ""


def meaning(r, labels_by_group, profile):
    # type: (Reading, Dict[str, str], Dict[str, Any]) -> str
    """What one sensor measures, in plain words."""
    raw = r.raw or {}
    extra = profile.get("channel_meanings", {}).get(raw.get("label") or "", "")
    if r.kind == GPU:
        return "GPU temperature as NVIDIA reports it (NVML)"
    if r.kind == CHIP and r.label:
        return r.label
    if r.kind == CHIP and r.group in labels_by_group:
        return "  copy of %s, read by the %s" % (r.group, device_meaning((r.raw or {}).get("device")))
    if extra:
        return extra
    ch = CHANNEL_MEANINGS.get((raw.get("label") or "").lower(), "")
    return "%s%s" % (device_meaning(raw.get("device")), ": " + ch if ch else "")


def role(r, stop_devices):
    # type: (Reading, List[str]) -> str
    """decides / own limit / recorded only / ignored (why)."""
    if r.quality != FRESH:
        return "ignored (%s)" % r.quality
    if r.kind == CHIP:
        return "decides"
    if r.kind == COMPONENT:
        if r.limit_c is None:
            return "recorded (no limit published)"
        device = (r.raw or {}).get("device")
        return "stops batch at its limit" if device in stop_devices else "recorded, warns near its limit"
    return "recorded only"


def _value(r):
    # type: (Reading) -> str
    """Temperature text; an invalid value is shown, but marked by its role."""
    v = r.temp_c if r.temp_c is not None else (r.raw or {}).get("value_c")
    return "-" if v is None else "%.1f" % v


def render(readings, settings, gpu, facts, now_text):
    # type: (List[Reading], Dict[str, Any], Any, Dict[str, Any], str) -> str
    """The whole screen as text."""
    profile = settings.get("_profile") or {}
    labels = {r.group: r.label for r in readings if r.kind == CHIP and r.label and r.group}
    stop_devices = settings.get("component_stop_devices") or []
    chips = [r for r in readings if r.kind == CHIP and r.quality == FRESH]
    hottest = max(chips, key=lambda r: r.temp_c) if chips else None
    stop = settings.get("stop_c")
    lines = ["heatguard show    %s (%s) on %s    %s" % (profile.get("platform", "no profile"),
                                                      profile.get("validation_status", "-"),
                                                      facts.get("dmi_product") or facts.get("gpu_name") or "this machine",
                                                      now_text)]
    head = "hottest: %s %.1f C (%s)" % (hottest.sensor, hottest.temp_c, hottest.label or labels.get(hottest.group, "")) \
        if hottest else "hottest: no valid chip sensor"
    if hottest and stop:
        head += "    stop level %.1f C (%.1f C headroom)" % (stop, stop - hottest.temp_c)
    if gpu is not None:
        head += "    GPU %s W, utilisation %s %%" % ("-" if gpu.power_w is None else "%.1f" % gpu.power_w,
                                                   "-" if gpu.util_pct is None else "%.0f" % gpu.util_pct)
    points = sorted({r.group for r in chips if r.group})
    lines += [head, "%d chip sensors cover %d physical points (%s); copies of one point count once."
              % (len(chips), len(points), ", ".join(points)), ""]
    groups = [("CHIP SENSORS: the hottest valid one is compared with the stop level", [r for r in readings if r.kind == CHIP]),
              ("COMPONENTS: judged against their own limit", [r for r in readings if r.kind == COMPONENT]),
              ("RECORDED ONLY", [r for r in readings if r.kind == GPU])]
    fmt = "  %-19s %-30s %-44s %7s  %-11s %s"
    for title, rows in groups:
        if not rows:
            continue
        lines += [title, fmt % ("sensor", "machine name (file read)", "meaning", "temp C", "limit C", "role")]
        # each physical point first, its copies (firmware, kernel) underneath it
        for r in sorted(rows, key=lambda x: (x.group or x.sensor, x.sensor != x.group, x.sensor)):
            path = ((r.raw or {}).get("path") or (r.raw or {}).get("source") or "").replace("/sys/class/", "")
            limit = "-" if r.limit_c is None else "%.2f %s" % (r.limit_c, (r.raw or {}).get("limit_source") or "")
            lines.append(fmt % (r.sensor, path[-30:], meaning(r, labels, profile)[:44], _value(r), limit,
                                role(r, stop_devices)))
        lines.append("")
    return "\n".join(lines)
