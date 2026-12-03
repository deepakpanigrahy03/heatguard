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
    ("spbm", "spark_hwmon"), ("acpi_fan", "fan"), ("thinkpad", "ThinkPad embedded controller"),
]
CHANNEL_MEANINGS = {"composite": "whole-drive temperature", "sensor_1": "sensor 1",
                    "sensor_2": "sensor 2", "asic": "chip", "cpu": "CPU", "gpu": "graphics"}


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
    if r.kind == COMPONENT and r.label:  # a source that names its own sensors (macOS)
        return r.label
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
    if (r.raw or {}).get("unit") == "level":  # macOS thermal pressure: a level, not degrees
        return "-" if v is None else "%d %s" % (v, (r.raw or {}).get("name") or "")
    return "-" if v is None else "%.1f" % v


def _extras_lines(extras, profile):
    # type: (Dict[str, Any], Dict[str, Any]) -> List[str]
    """Power rails, energy and status from the profile's extras device (spark_hwmon on GB10)."""
    spec = profile.get("extras") or {}
    if not extras:  # the profile expects the device but this machine lacks it: say so, plainly
        return ["POWER AND STATUS: " + spec["absent_note"], ""] if spec.get("absent_note") else []
    status, power = extras.get("status") or {}, extras.get("power_w") or {}
    lines = ["POWER AND STATUS (%s)" % spec.get("note", extras.get("device"))]
    for name, text in (spec.get("status") or {}).items():
        value = status.get(name)
        flag = ""  # PROCHOT is a firmware flag (1 even at idle on the GN100): listed, never flagged
        lines.append("  %-12s %-6s %s%s" % (name, "-" if value is None else value, text, flag))
    meanings = spec.get("power_meanings") or {}
    for label in sorted(power, key=lambda x: -(power[x] or 0)):
        w = power[label]
        lines.append("  %-12s %8s W  %s" % (label, "-" if w is None else "%.1f" % w, meanings.get(label, "")))
    return lines + [""]


def prepare(readings, settings, facts):
    # type: (List[Reading], Dict[str, Any], Dict[str, Any]) -> Dict[str, Any]
    """Everything both screens (plain and colour) show, computed once."""
    labels = {r.group: r.label for r in readings if r.kind == CHIP and r.label and r.group}
    chips = [r for r in readings if r.kind == CHIP and r.quality == FRESH]
    groups = [("CHIP SENSORS: the hottest valid one is compared with the stop level",
               [r for r in readings if r.kind == CHIP]),
              ("COMPONENTS: judged against their own limit", [r for r in readings if r.kind == COMPONENT]),
              ("RECORDED ONLY", [r for r in readings if r.kind == GPU])]
    ordered = [(title, sorted(rows, key=lambda x: (x.quality != FRESH, x.group or x.sensor, x.sensor != x.group,
                                                   x.sensor)))  # ignored sensors last
               for title, rows in groups if rows]
    return {"profile": settings.get("_profile") or {}, "labels": labels, "chips": chips,
            "stop_devices": settings.get("component_stop_devices") or [],
            "hottest": max(chips, key=lambda r: r.temp_c) if chips else None, "stop": settings.get("stop_c"),
            "machine": facts.get("dmi_product") or (facts.get("gpu_name") if facts.get("gpu_name") != "CPU" else None)
            or "this machine",
            "points": sorted({r.group for r in chips if r.group}), "groups": ordered}


MAX_LISTED = 8  # longer lists (e.g. 24 Mac die probes) are summarised


def points_text(points):
    # type: (List[str]) -> str
    """The physical points, or the first and last with a count when there are many."""
    if len(points) <= MAX_LISTED:
        return ", ".join(points)
    return "%s ... %s" % (", ".join(points[:3]), points[-1])


def top_peaks(peaks):
    # type: (Dict[str, float]) -> List[str]
    """Points to show in the peak line: all, or the hottest few when there are many."""
    names = sorted(peaks)
    return names if len(names) <= MAX_LISTED else sorted(peaks, key=lambda g: -peaks[g])[:5]


def file_read(r):
    # type: (Reading) -> str
    """The file a sensor is read from, without the /sys/class/ prefix."""
    return ((r.raw or {}).get("path") or (r.raw or {}).get("source") or "").replace("/sys/class/", "")


def limit_text(r):
    # type: (Reading) -> str
    """A component's own limit and where it comes from (max or crit), or '-'."""
    if r.limit_c is not None and (r.raw or {}).get("unit") == "level":
        return "%d %s" % (r.limit_c, {0: "nominal", 1: "fair", 2: "serious", 3: "critical"}.get(int(r.limit_c), ""))
    return "-" if r.limit_c is None else "%.2f %s" % (r.limit_c, (r.raw or {}).get("limit_source") or "")


def render(readings, settings, gpu, facts, now_text, extras=None, peaks=None):
    # type: (List[Reading], Dict[str, Any], Any, Dict[str, Any], str, Optional[Dict[str, Any]], Optional[Dict[str, float]]) -> str  # noqa: E501
    """The whole screen as plain text; peaks (point -> highest C so far) adds a line in watch mode."""
    m = prepare(readings, settings, facts)
    profile, labels, stop_devices, chips = m["profile"], m["labels"], m["stop_devices"], m["chips"]
    hottest, stop, machine = m["hottest"], m["stop"], m["machine"]
    lines = ["heatguard show    %s (%s) on %s    %s" % (profile.get("platform", "no profile"),
                                                      profile.get("validation_status", "-"), machine, now_text)]
    head = "hottest: no valid chip sensor"
    if hottest:
        what = hottest.label or labels.get(hottest.group) or meaning(hottest, labels, profile)
        head = "hottest: %s %.1f C%s" % (hottest.sensor, hottest.temp_c, ", " + what if what else "")
    if hottest and stop:
        head += "    stop level %.1f C (%.1f C headroom)" % (stop, stop - hottest.temp_c)
    if gpu is not None:
        head += "    %s %s W, utilisation %s %%, clock %s MHz" % ("CPU" if gpu.source == "cpu" else "GPU",
            "-" if gpu.power_w is None else "%.1f" % gpu.power_w,
            "-" if gpu.util_pct is None else "%.0f" % gpu.util_pct,
            "-" if getattr(gpu, "clock_mhz", None) is None else "%.0f" % gpu.clock_mhz)
    points = m["points"]
    lines += [head, "%d chip sensors cover %d physical points (%s); copies of one point count once."
              % (len(chips), len(points), points_text(points)), ""]
    fmt = "  %-19s %-30s %-44s %7s  %-11s %s"
    if peaks:
        lines += ["peak since start: " + "  ".join("%s %.1f" % (g, peaks[g]) for g in top_peaks(peaks)), ""]
    for title, rows in m["groups"]:
        lines += [title, fmt % ("sensor", "machine name (file read)", "meaning", "temp C", "limit C", "role")]
        for r in rows:  # each physical point first, its copies (kernel, spark_hwmon) underneath it
            lines.append(fmt % (r.sensor, file_read(r)[-30:], meaning(r, labels, profile)[:44], _value(r),
                                limit_text(r), role(r, stop_devices)))
        lines.append("")
    lines += _extras_lines(extras or {}, profile)
    return "\n".join(lines)
