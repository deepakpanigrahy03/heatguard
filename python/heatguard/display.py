"""The colour screen of `heatguard show`, drawn with rich.

Only `show` uses this module; the watchdog, its keeper and every safety path never import it,
so a missing or broken colour library can never weaken protection. When rich is not
installed, the output is not a terminal, or NO_COLOR is set, `show` prints the plain screen.

Colours carry meaning, never decoration:
  green   far from the limit (more than 15 C of headroom)
  yellow  getting close (5 to 15 C)
  red     near or over the limit (under 5 C), PROCHOT active, GPU clock throttled
  cyan    sensors that decide a stop
  grey    copies of a point already shown, and values that are only recorded
"""

import os
import sys
from typing import Any, Dict, List, Optional

from heatguard.sensors import CHIP, COMPONENT, FRESH, GPU, Reading
from heatguard.show import _value, file_read, limit_text, meaning, points_text, prepare, role, top_peaks

ACCENT = "#ff4d5e"  # the heatguard red
CALM, NEAR, HOT = "green3", "gold1", ACCENT


def available():
    # type: () -> bool
    """True when the colour screen can be drawn: rich installed, a terminal, NO_COLOR not set."""
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    try:
        import rich  # noqa: F401
    except ImportError:
        return False
    return True


def heat_style(value_c, limit_c):
    # type: (Optional[float], Optional[float]) -> str
    """Colour of a temperature by its headroom to a limit."""
    if value_c is None or limit_c is None:
        return "default"
    headroom = limit_c - value_c
    return CALM if headroom > 15 else NEAR if headroom > 5 else "bold " + HOT


def _role_text(r, stop_devices, copy=False):
    # type: (Reading, List[str], bool) -> Any
    """The role as a coloured badge; a copy of a point already shown is dimmed."""
    from rich.text import Text
    text = role(r, stop_devices)
    if r.quality != FRESH:
        return Text("○ " + text, style="magenta")
    if text == "decides":
        return Text("● decides (copy)", style="dim cyan") if copy else Text("● decides", style="bold cyan")
    if text.startswith("stops batch"):
        return Text("■ " + text, style=ACCENT)
    return Text("· " + text, style="grey50")


def _bar(value, top, width=24, style=CALM):
    # type: (float, float, int, str) -> Any
    """A horizontal bar: value out of top."""
    from rich.text import Text
    filled = 0 if top <= 0 else max(0, min(width, int(round(width * value / top))))
    return Text("█" * filled, style=style) + Text("░" * (width - filled), style="grey23")


def _header(m, gpu, now_text, clock_limit):
    # type: (Dict[str, Any], Any, str, Optional[float]) -> Any
    """The top panel: machine, hottest point, headroom bar, GPU power, utilisation and clock."""
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    hottest, stop, profile = m["hottest"], m["stop"], m["profile"]
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="grey62", justify="right")
    grid.add_column()
    if hottest is not None:
        name = hottest.label or m["labels"].get(hottest.group) or meaning(hottest, m["labels"], profile)
        line = Text("%.1f C   " % hottest.temp_c, style=heat_style(hottest.temp_c, stop))
        line += Text(hottest.sensor + (", " + name if name else ""), style="grey70")
        grid.add_row("hottest", line)
        if stop:
            bar = _bar(hottest.temp_c, stop, 32, heat_style(hottest.temp_c, stop)) + Text("  ")
            bar += Text("%.1f C headroom to the stop level %.1f C" % (stop - hottest.temp_c, stop), style="grey70")
            grid.add_row("headroom", bar)
    else:
        grid.add_row("hottest", Text("no valid chip sensor", style="bold " + HOT))
    if gpu is not None:
        gtext = Text("%s W   " % ("-" if gpu.power_w is None else "%.1f" % gpu.power_w), style="bold")
        gtext += Text("utilisation %s %%   " % ("-" if gpu.util_pct is None else "%.0f" % gpu.util_pct))
        if gpu.temp_c is not None:  # NVIDIA's own temperature: shown here, never decides
            gtext += Text("NVIDIA temp %.0f C (recorded only)   " % gpu.temp_c, style="grey62")
        clock = getattr(gpu, "clock_mhz", None)
        if clock is not None:
            low = bool(clock_limit and gpu.util_pct is not None and gpu.util_pct >= 50 and clock < clock_limit)
            gtext += Text("clock %.0f MHz  " % clock, style="bold " + HOT if low else "default")
            if low:
                gtext += Text("THROTTLED (below %.0f MHz under load)" % clock_limit, style="bold " + HOT)
        grid.add_row("CPU" if gpu.source == "cpu" else "GPU", gtext)
    grid.add_row("covers", Text("%d chip sensors, %d physical points (%s); copies count once"
                                % (len(m["chips"]), len(m["points"]), points_text(m["points"])), style="grey62"))
    title = Text.assemble(("heatguard ", "bold " + ACCENT), ("show", "bold"))
    subtitle = Text("%s (%s) on %s   %s" % (profile.get("platform", "no profile"),
                                            profile.get("validation_status", "-"), m["machine"], now_text),
                    style="grey62")
    return Panel(grid, title=title, title_align="left", subtitle=subtitle, subtitle_align="right",
                 border_style=ACCENT, padding=(0, 1))


def _copies_text(group, rows):
    # type: (Optional[str], List[Reading]) -> Any
    """Compact view: how many copies a point has and whether they agree with it."""
    from rich.text import Text
    values = [r.temp_c for r in rows if r.group == group and r.quality == FRESH and r.temp_c is not None]
    if len(values) < 2:
        return Text("-", style="grey50")
    spread = max(values) - min(values)
    return Text("%d agree (%.1f C)" % (len(values) - 1, spread), style="grey50" if spread < 2 else "bold " + NEAR)


def _sensor_table(title, rows, m, compact=False):
    # type: (str, List[Reading], Dict[str, Any], bool) -> Any
    """One group of sensors: decisive points in colour, their copies indented in grey.

    compact: the copies are not listed; a column says how many there are and how far apart they read.
    """
    from rich import box
    from rich.table import Table
    from rich.text import Text
    table = Table(title=Text(title, style="bold"), title_justify="left", box=box.SIMPLE_HEAD,
                  header_style="grey62", border_style="grey30", pad_edge=False, expand=False)
    chips = any(r.kind == CHIP for r in rows)
    columns = [("sensor", {}), ("machine name (file read)", {"style": "grey50", "overflow": "fold"}),
               ("meaning", {}), ("temp C", {"justify": "right"}), ("limit C", {"justify": "right"}), ("role", {})]
    if compact and chips:
        columns.insert(4, ("copies", {}))
    for col, kw in columns:
        table.add_column(col, **kw)
    for r in rows:
        copy = r.kind == CHIP and r.group is not None and r.sensor != r.group
        if compact and copy:
            continue
        limit = r.limit_c if r.kind == COMPONENT else (m["stop"] if r.kind == CHIP else None)
        temp = Text(_value(r), style="grey50" if copy or r.quality != FRESH else heat_style(r.temp_c, limit))
        name = Text(("  └ " if copy else "") + r.sensor, style="grey50" if copy else "bold")
        what = Text(meaning(r, m["labels"], m["profile"]).strip(), style="grey50 italic" if copy else "default")
        cells = [name, file_read(r)[-34:], what, temp, limit_text(r), _role_text(r, m["stop_devices"], copy)]
        if compact and chips:
            cells.insert(4, _copies_text(r.group, rows) if r.group else Text("-", style="grey50"))
        table.add_row(*cells)
    return table


def _short(text, width):
    # type: (str, int) -> str
    """Text cut at a word boundary to fit width, with an ellipsis when cut."""
    if len(text) <= width:
        return text
    cut = text[:width - 1].rsplit(" ", 1)[0].rstrip(" (,;")
    return cut + "…"


def _rails_compact(power, meanings):
    # type: (Dict[str, Optional[float]], Dict[str, str]) -> Any
    """All rails in a few lines: three to a row, largest first."""
    from rich.table import Table
    from rich.text import Text
    grid = Table.grid(padding=(0, 3))
    for _ in range(3):
        grid.add_column()
    labels = sorted(power, key=lambda x: -(power[x] or 0))
    cells = [Text.assemble(("%-10s" % label, "bold"), ("%7s W  " % ("-" if power[label] is None else
                                                                   "%.1f" % power[label]), "default"),
                           (_short(meanings.get(label, ""), 26), "grey50")) for label in labels]
    for i in range(0, len(cells), 3):
        grid.add_row(*(cells[i:i + 3] + [Text("")] * (3 - len(cells[i:i + 3]))))
    return grid


def _power_panel(extras, profile, compact=False):
    # type: (Dict[str, Any], Dict[str, Any], bool) -> Any
    """spark_hwmon: PROCHOT and power-limit status, then the power rails (bars; compact: three per row)."""
    from rich import box
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich.console import Group
    spec = profile.get("extras") or {}
    status, power = extras.get("status") or {}, extras.get("power_w") or {}
    badges = Text()
    prochot = status.get("prochot")
    if prochot is not None:  # a firmware flag: on the GN100 it is 1 even at idle, so never shown as an alarm
        badges += Text(" PROCHOT %s " % prochot, style="bold grey85 on grey30") + Text("  ")
        badges += Text("firmware flag; not a throttle sign by itself     ", style="grey62")
    for name in ("pl_level", "tj_max_c"):
        if status.get(name) is not None:
            badges += Text("%s %s   " % (name, status[name]), style="grey70")
    if compact:
        border = "grey35"
        return Panel(Group(badges, _rails_compact(power, spec.get("power_meanings") or {})),
                     title=Text("POWER AND STATUS", style="bold"), title_align="left", border_style=border,
                     padding=(0, 1))
    rails = Table(box=box.SIMPLE_HEAD, header_style="grey62", pad_edge=False)
    for col, kw in (("rail", {"style": "bold"}), ("W", {"justify": "right"}), ("", {}),
                    ("meaning", {"style": "grey62"})):
        rails.add_column(col, **kw)
    meanings = spec.get("power_meanings") or {}
    top = max([w for w in power.values() if w] or [1.0])
    for label in sorted(power, key=lambda x: -(power[x] or 0)):
        w = power[label]
        rails.add_row(label, "-" if w is None else "%.1f" % w, _bar(w or 0.0, top, 20, "dodger_blue1"),
                      meanings.get(label, ""))
    border = "grey35"
    return Panel(Group(badges, rails), title=Text("POWER AND STATUS", style="bold"), title_align="left",
                 subtitle=Text(spec.get("note", extras.get("device", "")), style="grey50"), subtitle_align="right",
                 border_style=border, padding=(0, 1))


def screen(readings, settings, gpu, facts, now_text, extras=None, peaks=None, compact=False):
    # type: (List[Reading], Dict[str, Any], Any, Dict[str, Any], str, Optional[Dict[str, Any]], Optional[Dict[str, float]], bool) -> Any  # noqa: E501
    """The whole colour screen as one rich renderable (the same content as show.render).

    compact (for --watch in a window too short for everything): power and status right under the
    header, copies folded into a column, rails three to a row.
    """
    from rich.console import Group
    from rich.text import Text
    m = prepare(readings, settings, facts)
    parts = [_header(m, gpu, now_text, settings.get("clock_throttle_mhz"))]  # type: List[Any]
    if peaks:
        line = Text("peak since start  " if len(peaks) == len(top_peaks(peaks)) else "hottest peaks since start  ",
                    style="grey62")
        for g in top_peaks(peaks):
            line += Text("%s " % g, style="grey70") + Text("%.1f   " % peaks[g], style=heat_style(peaks[g], m["stop"]))
        parts.append(line)
    absent = m["profile"].get("extras", {}).get("absent_note") if not extras else None
    absent_line = Text.assemble(("POWER AND STATUS  ", "bold grey50"), (absent or "", "grey50")) if absent else None
    if compact:
        parts.append(_power_panel(extras, m["profile"], compact=True) if extras else absent_line)
    groups = m["groups"]
    if compact:  # NVIDIA's temperature is in the header; its own table would only push rows off screen
        groups = [(title, rows) for title, rows in groups if any(r.kind != GPU for r in rows)]
    parts += [_sensor_table(title, rows, m, compact) for title, rows in groups]
    if not compact:
        parts.append(_power_panel(extras, m["profile"]) if extras else absent_line)
    return Group(*[p for p in parts if p is not None])


def fits(console, renderable):
    # type: (Any, Any) -> bool
    """True when the renderable is no taller than the console window."""
    return len(console.render_lines(renderable, console.options, pad=False)) <= console.size.height
