"""0.4.0 phase 1: hard ceiling, a hold counted by time (a missing reading does not reset it), replay kit."""

import json
import os

from heatguard.replay import consecutive_rows_fire, episodes, heatguard_fire, read_trace, replay_file, Row
from heatguard.rules import StopCounter

# Dec 5, 2026, 01:46:33-38 on the GN100: the 01:46:35 row is missing (supervisor trace 20261204_2341)
DEC5 = [("01:46:32", 82.3), ("01:46:33", 84.5), ("01:46:34", 92.6), ("01:46:36", 95.6), ("01:46:37", 96.6),
        ("01:46:38", 89.5), ("01:46:39", 85.7)]


def _rows():
    return [Row(float(s.split(":")[2]), v, "acpi_z0_pkg_max", True) for s, v in DEC5]


def test_ceiling_stops_at_once():
    rule = StopCounter(92.0, 3, 1.0, 95.0)
    fired = [(r.t, r.hottest_c) for r in _rows() if rule.update(r.hottest_c, r.t)]
    assert fired[0] == (36.0, 95.6) and rule.fired_by == "ceiling"


def test_missing_reading_does_not_reset_the_hold():
    rule = StopCounter(92.0, 3, 1.0, None)  # no ceiling: the hold alone must catch it
    for t, v in [(34.0, 92.6), (35.0, None), (36.0, 95.6)]:
        hit = rule.update(v, t)
    assert hit and rule.fired_by == "hold" and rule.held_s(36.0) == 2.0


def test_a_cool_reading_resets_and_the_old_rule_misses_dec5():
    rule = StopCounter(92.0, 2, 1.0, None)
    assert not rule.update(92.5, 0.0) and not rule.update(90.0, 1.0) and not rule.update(92.5, 2.0)
    assert consecutive_rows_fire(_rows(), 93.0, 3) is None  # the rule recorded that night: no stop
    row, why = heatguard_fire(_rows(), 92.0, 2, 1.0, 95.0)
    assert row.t == 36.0 and why == "ceiling"


def test_two_readings_still_needed_below_the_ceiling():
    rule = StopCounter(92.0, 2, 1.0, 95.0)
    assert not rule.update(94.0, 0.0) and rule.update(94.0, 1.0)


def test_replay_a_supervisor_trace(tmp_path):
    csv_path = tmp_path / "thermal_supervisor_x_sensors.csv"
    lines = ["time,hottest_c,hottest_source,batch_running,restarts"]
    lines += ["2026-12-05 %s,%s,acpi_z0_pkg_max,1,0" % (s, v) for s, v in DEC5]
    csv_path.write_text("\n".join(lines) + "\n")
    (tmp_path / "thermal_supervisor_x.log").write_text(
        "2026-12-05 00:00:00 supervisor v2 start: stop 93.0 C x3 on the hottest sensor, resume <= 70.0 C\n")
    r = replay_file(str(csv_path), 92.0, 2, 1.0, 95.0)
    assert r["recorded_rule"] == (93.0, 3) and r["missing_rows"] == 1 and r["peak_c"] == 96.6
    (ep,) = r["episodes"]
    assert ep["heatguard"]["by"] == "ceiling" and ep["heatguard"]["value_c"] == 95.6
    assert ep["recorded_rule_fires"] is None and ep["batch_stopped"] is False and ep["missing_inside"] == 1


def test_replay_reads_heatguard_samples(tmp_path):
    p = tmp_path / "samples_s_w.csv"
    p.write_text("wall,mono,state,hottest_c,hottest_sensor\n1.0,1,RUNNING,93.0,zone0\n2.0,2,RUNNING,93.5,zone0\n"
                 "3.0,3,COOLING,80.0,zone0\n")
    rows = read_trace(str(p))
    assert [r.running for r in rows] == [True, True, False] and len(episodes(rows, 92.0)) == 1


def test_replay_command_json(tmp_path, capsys):
    from heatguard.cli import main
    csv_path = tmp_path / "thermal_supervisor_y_sensors.csv"
    csv_path.write_text("time,hottest_c,hottest_source,batch_running,restarts\n" +
                        "".join("2026-12-05 %s,%s,s,1,0\n" % (s, v) for s, v in DEC5))
    assert main(["replay", str(tmp_path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rule"]["hard_ceiling_c"] == 95.0 and out["traces"][0]["episodes"][0]["heatguard"]["by"] == "ceiling"
