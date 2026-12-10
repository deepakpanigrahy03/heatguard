"""Command line: heatguard run | status | resume | cancel | probe.

  heatguard run --settings FILE [--set key=value ...] -- <workload command>
  heatguard status --settings FILE          state file and heartbeat, as JSON
  heatguard resume --settings FILE          ask a paused watchdog to resume (resume rule, then start rule)
  heatguard cancel --settings FILE          stop the workload and end the batch
  heatguard probe --settings FILE           platform, sensors, decision and GPU, as JSON
  heatguard baseline --settings FILE        measure the loaded-idle floor (server loaded, no requests)
  heatguard show [--watch N] [--plain]      every sensor in a colour table with what it means (reads only)
  heatguard record [--out DIR] [--duration S]  write samples, PROCHOT and clock events and a summary,
                                            without supervising anything (safe beside any batch)
  heatguard wait-cool --max-c C --hold-s S  exit 0 once the hottest sensor stayed at or below C for S s
  heatguard live                            what a running heatguard sees now (live.json), as JSON
  heatguard estimate --gpu-w W --cpu-w W    where this average power settles, and whether it is safe
  heatguard mem-check --weights-gb G [--reserve-gb R | --engine-fraction F]  would a model server fit?
  heatguard report SUMMARY_JSON             print a session report again
  heatguard levels                          this machine's stop, warning, ceiling and start levels, and their source
"""

import argparse
import json
import logging
import os
import signal
import sys
import time
import uuid
from dataclasses import asdict
from typing import Any, List, Optional

from heatguard.clock import SystemClock
from heatguard.heartbeat import read_heartbeat
from heatguard.lock import AlreadyRunning
from heatguard.parts import build_power, build_sensors, build_verifier, protection_refusal
from heatguard.policy import FloorMeter, alias_spreads, guarded_summary
from heatguard.profiles import machine_facts
from heatguard.record import SamplesCsv
from heatguard.show import render
from heatguard.settings import SettingsError, load_settings
from heatguard.statefile import atomic_write_json, read_json
from heatguard.states import State
from heatguard.watchdog import Watchdog, file_paths
from heatguard.workload import LaunchError, Launcher

logger = logging.getLogger("heatguard")

EXIT_OK, EXIT_ERROR, EXIT_REFUSED, EXIT_CANCELLED = 0, 1, 2, 3


OVERVIEW = """heatguard: a thermal watchdog. It runs any command and stops it before the machine overheats.

Look (changes nothing):
  heatguard show [--watch 1]        every sensor now, in a colour table
  heatguard levels                  this machine's stop, warning, ceiling and start temperatures
  heatguard probe                   the machine, its sensors and where every setting comes from
  heatguard live                    what a running guard sees right now

Guard a command:
  heatguard run -- <command>        start the command and stop it if the chip gets too hot
                                    e.g. heatguard run -- python train.py
  heatguard status                  is a guard running, and in which state
  heatguard resume | cancel         carry on after a pause | stop the command and end

Record (never acts, safe beside any job):
  heatguard record [--duration 60]  every sensor every second, and a report at the end
  heatguard report <summary.json>   print a finished session's report again

Ask before starting work:
  heatguard wait-cool --max-c 58 --hold-s 30   wait until cool enough for long enough
  heatguard estimate --gpu-w 40 --cpu-w 12     where this power would settle, and whether it is safe
  heatguard mem-check --weights-gb 60          would a model this size fit in memory
  heatguard baseline                           how warm the machine sits when loaded but idle

Check old recordings (no hardware):
  heatguard check-traces <folder>   replay recorded temperature files through the stop rule

More on one command: heatguard <command> --help        Guides: docs/USER_GUIDE.md, docs/PLATFORMS.md
"""

HELP = {
    "run": ("guard a command: stop it if the chip gets too hot",
            "examples:\n  heatguard run -- python train.py\n  heatguard run -- bash my_batch.sh\n"
            "  heatguard run --set after_heat_stop=\\\"return\\\" -- <command>   end after a heat stop "
            "(exit 77-81) instead of cooling and restarting"),
    "status": ("is a guard running, and in which state", None),
    "resume": ("let a paused guard carry on (it still waits to cool)", None),
    "cancel": ("stop the guarded command and end the run", None),
    "probe": ("the machine, its sensors and where every setting comes from (JSON)", None),
    "baseline": ("measure how warm the machine sits when loaded but idle", None),
    "show": ("every sensor now, in a colour table", "example:\n  heatguard show --watch 1"),
    "record": ("record every sensor every second, never act; a report at the end",
               "example:\n  heatguard record --duration 60 --out /tmp/my_recording"),
    "wait-cool": ("wait until the hottest sensor stayed at or below a level for some seconds",
                  "example:\n  heatguard wait-cool --max-c 58 --hold-s 30 --timeout 3600"),
    "live": ("what a running guard sees right now (live.json)", None),
    "estimate": ("where an average power would settle, and whether that is safe",
                 "example:\n  heatguard estimate --gpu-w 40 --cpu-w 12"),
    "mem-check": ("would a model server fit in memory", "example:\n  heatguard mem-check --weights-gb 60 "
                  "--engine-fraction 0.8"),
    "levels": ("this machine's stop, warning, ceiling and start temperatures, and their source", None),
}


def _parser():
    # type: () -> argparse.ArgumentParser
    """Shared options on every subcommand."""
    p = argparse.ArgumentParser(prog="heatguard", description=OVERVIEW,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", metavar="<command>")
    for name in ("run", "status", "resume", "cancel", "probe", "baseline", "show", "record", "wait-cool",
                 "live", "estimate", "mem-check", "levels"):
        short, examples = HELP[name]
        sp = sub.add_parser(name, help=short, description=short, epilog=examples,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
        sp.add_argument("--settings", help="settings file (JSON or YAML)")
        sp.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
        if name == "run":
            sp.add_argument("command", nargs=argparse.REMAINDER)
        if name == "show":
            sp.add_argument("--watch", type=float, default=None, metavar="SECONDS",
                            help="refresh every SECONDS until Ctrl+C, like watch nvidia-smi")
            sp.add_argument("--plain", action="store_true",
                            help="plain text, no colour (also when piped or NO_COLOR is set)")
        if name == "wait-cool":
            sp.add_argument("--max-c", type=float, required=True, help="cool means at or below this temperature")
            sp.add_argument("--hold-s", type=float, required=True, help="for this many seconds without a break")
            sp.add_argument("--timeout", type=float, default=None, metavar="SECONDS",
                            help="give up after SECONDS (exit 124); default: wait as long as needed")
        if name == "live":
            sp.add_argument("--max-age", type=float, default=5.0, metavar="SECONDS",
                            help="older than this counts as not watching now (exit 1); default 5")
        if name == "estimate":
            sp.add_argument("--gpu-w", type=float, required=True, help="expected average GPU power, W")
            sp.add_argument("--cpu-w", type=float, required=True, help="expected average CPU power, W")
            sp.add_argument("--margin-c", type=float, default=None, help="safety margin in C (default 6)")
        if name == "mem-check":
            sp.add_argument("--weights-gb", type=float, required=True, help="model weights, GB")
            sp.add_argument("--reserve-gb", type=float, default=None, help="memory the server reserves, GB")
            sp.add_argument("--engine-fraction", type=float, default=None,
                            help="or the engine's memory setting as a fraction of all memory (e.g. 0.8)")
        if name == "record":
            sp.add_argument("--out", default=None, metavar="DIR",
                            help="folder for the files (default: <state_dir>/record)")
            sp.add_argument("--duration", type=float, default=None, metavar="SECONDS",
                            help="stop after SECONDS (default: until Ctrl+C or SIGTERM)")
    rep = sub.add_parser("report", help="print the report of a finished session",
                         description="print the report of a finished session",
                         epilog="example:\n  heatguard report /tmp/my_recording/summary_*.json",
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    rep.add_argument("summary", help="summary_<session>_<id>.json")
    rp = sub.add_parser("check-traces", help="replay recorded temperature files through the stop rule (no hardware)",
                        description="replay recorded temperature files through the stop rule (no hardware)",
                        epilog="example:\n  heatguard check-traces ~/.local/state/heatguard",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    rp.add_argument("paths", nargs="+", help="trace CSV files or folders (heatguard samples, supervisor sensors)")
    rp.add_argument("--stop-c", type=float, default=92.0, help="stop level (default 92)")
    rp.add_argument("--hits", type=int, default=2, help="readings held at or above it (default 2)")
    rp.add_argument("--tick-s", type=float, default=1.0, help="seconds between readings (default 1)")
    rp.add_argument("--ceiling", default="95", help="hard ceiling in C, or 'none' (default 95)")
    rp.add_argument("--json", action="store_true", help="results as JSON")
    return p


def cmd_wait_cool(settings, max_c, hold_s, timeout_s):
    # type: (dict, float, float, Optional[float]) -> int
    """Exit 0 once cool (JSON result on stdout); 124 on timeout; 3 when interrupted."""
    from heatguard.cool import EXIT_COOL, EXIT_TIMED_OUT, wait_until_cool
    sensors, _ = build_sensors(settings)
    stop = {"now": False}
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.__setitem__("now", True))
    result = wait_until_cool(sensors, SystemClock(), max_c, hold_s, timeout_s, settings["tick_s"],
                             settings["log_every_s"], stop=lambda: stop["now"])
    _out(result)
    if result["cool"]:
        return EXIT_COOL
    return EXIT_TIMED_OUT if result["reason"] == "timed out" else EXIT_CANCELLED


def cmd_live(settings, max_age_s):
    # type: (dict, float) -> int
    """Print the freshest live view; exit 0 when fresh, 1 when stale or absent."""
    from heatguard.api import live_status
    view = live_status(settings, max_age_s)
    _out(view if view is not None else {"fresh": False, "reason": "no heatguard run or record has written live.json"})
    return EXIT_OK if view and view["fresh"] else EXIT_ERROR


def cmd_estimate(settings, gpu_w, cpu_w, margin_c):
    # type: (dict, float, float, Optional[float]) -> int
    """Exit 0 safe, 1 too hot, 2 no formula for this platform."""
    from heatguard.api import ESTIMATE_MARGIN_C, estimate
    result = estimate(gpu_w, cpu_w, settings, ESTIMATE_MARGIN_C if margin_c is None else margin_c)
    _out(result)
    if not result["available"]:
        return EXIT_REFUSED
    return EXIT_OK if result["safe"] else EXIT_ERROR


def cmd_mem_check(settings, weights_gb, reserve_gb, engine_fraction):
    # type: (dict, float, Optional[float], Optional[float]) -> int
    """Exit 0 fits, 1 refused, 2 not set or not readable here."""
    from heatguard.api import memory_check
    result = memory_check(weights_gb, reserve_gb, engine_fraction, settings)
    _out(result)
    if result["ok"] is None:
        return EXIT_REFUSED
    if not result["ok"]:
        logger.error("refused: %s", result["reason"])
    return EXIT_OK if result["ok"] else EXIT_ERROR


def cmd_report(path):
    # type: (str) -> int
    """Rebuild and print a session report from its summary."""
    from heatguard import report
    if not os.path.isfile(path):
        logger.error("not found: %s", path)
        return EXIT_REFUSED
    text_path = report.write(path)
    with open(text_path) as f:
        sys.stdout.write(f.read())
    return EXIT_OK


def cmd_check_traces(args):
    # type: (argparse.Namespace) -> int
    """Check recorded traces against the stop rule; print the report (or JSON)."""
    from heatguard.traces import expand, replay_file, report
    ceiling = None if str(args.ceiling).lower() == "none" else float(args.ceiling)
    missing = [p for p in args.paths if not os.path.exists(p)]
    if missing:
        logger.error("not found: %s", ", ".join(missing))
        return EXIT_REFUSED
    files = expand(args.paths)
    if not files:
        logger.error("no trace files (*_sensors.csv or samples_*.csv) in %s", ", ".join(args.paths))
        return EXIT_REFUSED
    results = [replay_file(f, args.stop_c, args.hits, args.tick_s, ceiling) for f in files]
    if args.json:
        _out({"rule": {"stop_c": args.stop_c, "hits": args.hits, "tick_s": args.tick_s, "hard_ceiling_c": ceiling},
              "traces": results})
    else:
        sys.stdout.write(report(results, args.stop_c, args.hits, args.tick_s, ceiling) + "\n")
    return EXIT_OK


def _out(data):
    # type: (object) -> None
    """Command output (not logging) goes to stdout as JSON."""
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


def cmd_run(settings, command):
    # type: (dict, List[str]) -> int
    """Run the watchdog in the foreground until DONE or CANCELLED."""
    command = command[1:] if command[:1] == ["--"] else command
    if not command:
        sys.stderr.write("heatguard run needs the command to guard after --, for example:\n"
                         "  heatguard run -- python train.py\n  heatguard run -- bash my_batch.sh\n"
                         "More: heatguard run --help\n")
        return EXIT_REFUSED
    clock = SystemClock()
    watchdog_id = uuid.uuid4().hex[:12]
    paths = file_paths(settings)
    sensors, gpu = build_sensors(settings)
    refusal = protection_refusal(settings, sensors)
    if refusal:
        logger.error("refusing to protect: %s", refusal)
        return EXIT_REFUSED
    power = build_power(settings, gpu)
    launcher = Launcher(settings, watchdog_id, paths["heartbeat"], paths["keeper_events"])
    recorder = SamplesCsv(settings["state_dir"], settings["session_id"] or "session", watchdog_id) \
        if settings["record_csv"] else None
    dog = Watchdog(settings, command, sensors, launcher, build_verifier(settings, power), clock, watchdog_id,
                   recorder=recorder, power_reader=power)
    # SIGTERM / SIGINT mean "stop the batch": the workload must not outlive supervision.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(dog, "cancel_requested", True))
    logger.info("watchdog %s starting: supervision=%s test_mode=%s", watchdog_id,
                launcher.supervision, settings["test_mode"])
    dog.start()
    final = dog.run()
    if final is State.DONE and dog.exit_code is not None:
        logger.info("run ended: %s (exit code %d); details in %s", dog.ended_by, dog.exit_code, dog.paths["result"])
        return dog.exit_code
    return EXIT_OK if final is State.DONE else EXIT_CANCELLED


def cmd_status(settings):
    # type: (dict) -> int
    """State file plus heartbeat freshness."""
    paths = file_paths(settings)
    beat = read_heartbeat(paths["heartbeat"], settings["heartbeat_stale_s"], time.monotonic())
    _out({"state_file": read_json(paths["state"]), "heartbeat": beat._asdict()})
    return EXIT_OK


def cmd_request(settings, action):
    # type: (dict, str) -> int
    """Leave a request for the running watchdog; it acts on its next tick."""
    path = file_paths(settings)["request"]
    atomic_write_json(path, {"action": action, "wall": time.time()}, durable=False)
    logger.info("request %r written to %s", action, path)
    return EXIT_OK


def cmd_probe(settings):
    # type: (dict) -> int
    """Platform, profile status, every sensor, the decision and the GPU, in one read."""
    source, gpu = build_sensors(settings)
    readings = source.read()
    hottest = source.hottest()
    profile = settings["_profile"] or {}
    power = build_power(settings, gpu).read()
    _out({
        "platform": profile.get("platform"), "profile_status": profile.get("validation_status"),
        "profile_path": profile.get("_path"), "machine": machine_facts(power.name),
        "protection_refusal": protection_refusal(settings, source),
        "missing_expected_zones": source.missing_expected() if hasattr(source, "missing_expected") else None,
        "hottest": asdict(hottest) if hottest else None,
        "alias_disagreements": alias_spreads(readings, settings["alias_tolerance_c"]),
        "guarded": guarded_summary(readings, settings["component_stop_devices"],
                                   source.missing_expected() if hasattr(source, "missing_expected") else []),
        "gpu": power._asdict(), "readings": [asdict(r) for r in readings],
        "settings_provenance": {k: v for k, v in settings["_provenance"].items() if v != "default"},
    })
    return EXIT_OK


def cmd_show(settings, watch, plain=False):
    # type: (dict, Optional[float], bool) -> int
    """The sensor table, once or every `watch` seconds; in colour on a terminal."""
    from heatguard import display
    if not plain and display.available():
        return _show_colour(settings, watch)
    source, gpu = build_sensors(settings)
    power = build_power(settings, gpu)
    facts, peaks = None, {}
    while True:
        readings = source.read()
        sample = power.read()
        facts = facts or machine_facts(sample.name)
        for r in readings:  # highest value of each physical point since show started
            if r.kind == "chip" and r.quality == "fresh" and r.temp_c is not None and r.group:
                peaks[r.group] = max(peaks.get(r.group, r.temp_c), r.temp_c)
        screen = render(readings, settings, sample, facts, time.strftime("%Y-%m-%d %H:%M:%S"),
                        getattr(source, "extras_last", None), peaks if watch else None)
        sys.stdout.write(("\033[H\033[2J" if watch else "") + screen + "\n")
        sys.stdout.flush()
        if not watch:
            return EXIT_OK
        try:
            time.sleep(watch)
        except KeyboardInterrupt:
            return EXIT_OK


def _show_colour(settings, watch):
    # type: (dict, Optional[float]) -> int
    """The colour screen; --watch redraws in place (no flicker) until Ctrl+C."""
    from rich.console import Console
    from rich.live import Live
    from heatguard import display
    source, gpu = build_sensors(settings)
    power = build_power(settings, gpu)
    console, state = Console(), {"facts": None, "peaks": {}}

    def frame():
        # type: () -> Any
        """Read everything once and build the screen; compact when the full one does not fit the window."""
        readings, sample = source.read(), power.read()
        state["facts"] = state["facts"] or machine_facts(sample.name)
        for r in readings:
            if r.kind == "chip" and r.quality == "fresh" and r.temp_c is not None and r.group:
                state["peaks"][r.group] = max(state["peaks"].get(r.group, r.temp_c), r.temp_c)
        args = (readings, settings, sample, state["facts"], time.strftime("%Y-%m-%d %H:%M:%S"),
                getattr(source, "extras_last", None), state["peaks"] if watch else None)
        full = display.screen(*args)
        if not watch or display.fits(console, full):  # a single show scrolls, so it never needs compact
            return full
        return display.screen(*args, compact=True)
    if not watch:
        console.print(frame())
        return EXIT_OK
    try:
        # redraw in place in the normal screen (an alternate screen hid errors on macOS)
        with Live(frame(), console=console, auto_refresh=False, screen=False, transient=False) as live:
            while True:
                time.sleep(watch)
                live.update(frame(), refresh=True)
    except KeyboardInterrupt:
        return EXIT_OK


def cmd_record(settings, out_dir, duration_s):
    # type: (dict, Optional[str], Optional[float]) -> int
    """Record only: rows, change events and a summary; Ctrl+C or SIGTERM ends it cleanly."""
    from heatguard.observe import SignalRecorder
    source, _ = build_sensors(settings)
    folder = out_dir or os.path.join(settings["state_dir"], "record")
    rec = SignalRecorder(settings, source, SystemClock(), folder)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(rec, "stop_requested", True))
    logger.info("recording to %s every %.1f s (session %s); Ctrl+C to stop", folder, settings["tick_s"],
                rec.session_id)
    rec.run(duration_s)
    return EXIT_OK


def cmd_baseline(settings):
    # type: (dict) -> int
    """Measure the loaded-idle floor once, as the watchdog would before its first start."""
    source, gpu = build_sensors(settings)
    power = build_power(settings, gpu)
    meter = FloorMeter(settings["floor_window_s"], settings["floor_max_slope_c_per_min"],
                       settings["floor_min_points"])
    clock = SystemClock()
    begin = clock.monotonic()
    logger.info("baseline: settling %.0f s, then %.0f s windows until flat (slope within %.2f C/min)",
                settings["floor_settle_s"], settings["floor_window_s"], settings["floor_max_slope_c_per_min"])
    clock.sleep(settings["floor_settle_s"])
    while clock.monotonic() - begin < settings["floor_settle_s"] + settings["floor_timeout_s"]:
        source.read()
        hottest = source.hottest()
        result = meter.add(clock.monotonic(), hottest.temp_c if hottest else None, power.read().power_w)
        if result is not None and result.stable:
            _out(dict(result._asdict(), sensor=hottest.sensor if hottest else None, outcome="ok"))
            return EXIT_OK
        if result is not None:
            logger.info("baseline: not flat yet (slope %s C/min over %d samples)", result.slope_c_per_min,
                        result.samples)
        clock.sleep(settings["tick_s"])
    _out({"outcome": "not_stable"})
    return EXIT_REFUSED


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    """Entry point for the heatguard command."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = _parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd is None:  # plain `heatguard`: the overview, not an error
        sys.stdout.write(OVERVIEW)
        return EXIT_OK
    if args.cmd == "check-traces":
        return cmd_check_traces(args)  # no machine, no settings: traces only
    if args.cmd == "report":
        return cmd_report(args.summary)  # files only
    if args.cmd == "show":
        logging.getLogger("heatguard").setLevel(logging.WARNING)  # a clean screen, from the very start
    overrides = list(args.set)
    named = any(o.startswith(("platform=", "sensor_source=")) for o in overrides)
    if args.cmd in ("show", "probe", "record", "run", "baseline", "status", "resume", "cancel", "wait-cool",
                    "live", "estimate", "mem-check", "levels") \
            and not args.settings \
            and not named:
        overrides.insert(0, 'platform="auto"')  # reading needs no settings: recognise the machine
    try:
        settings = load_settings(args.settings, overrides=overrides)
    except (SettingsError, OSError) as e:
        logger.error("settings: %s", e)
        return EXIT_REFUSED
    try:
        if args.cmd == "run":
            return cmd_run(settings, args.command)
        if args.cmd == "status":
            return cmd_status(settings)
        if args.cmd == "probe":
            return cmd_probe(settings)
        if args.cmd == "baseline":
            return cmd_baseline(settings)
        if args.cmd == "wait-cool":
            return cmd_wait_cool(settings, args.max_c, args.hold_s, args.timeout)
        if args.cmd == "live":
            return cmd_live(settings, args.max_age)
        if args.cmd == "estimate":
            return cmd_estimate(settings, args.gpu_w, args.cpu_w, args.margin_c)
        if args.cmd == "levels":
            from heatguard.api import levels
            _out(levels(settings))
            return EXIT_OK
        if args.cmd == "mem-check":
            return cmd_mem_check(settings, args.weights_gb, args.reserve_gb, args.engine_fraction)
        if args.cmd == "record":
            return cmd_record(settings, args.out, args.duration)
        if args.cmd == "show":
            try:
                return cmd_show(settings, args.watch, args.plain)
            except KeyboardInterrupt:
                return EXIT_OK
        return cmd_request(settings, args.cmd)
    except AlreadyRunning as e:
        logger.error("%s", e)
        return EXIT_REFUSED
    except LaunchError as e:
        logger.error("launch: %s", e)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
