"""Process layer: the Linux (/proc) and portable (ps, used on macOS) backends must agree."""

import os
import subprocess
import sys
import tempfile
import time

import pytest

from heatguard import processes
from heatguard.processes import LinuxProcTable, PsProcessTable, ProcInfo

linux_only = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")


def _group():
    """A real process group: a shell plus two children, in a new session."""
    proc = subprocess.Popen(["sh", "-c", "sleep 600 & sleep 600; wait"], start_new_session=True)
    time.sleep(0.3)
    return proc


def _end(proc):
    os.killpg(proc.pid, 9)
    proc.wait()


@linux_only
def test_proc_and_ps_find_the_same_members():
    proc = _group()
    try:
        linux, ps = LinuxProcTable(), PsProcessTable()
        a = sorted(linux.group_members(proc.pid, linux.start_of(proc.pid)))
        b = sorted(ps.group_members(proc.pid, ps.start_of(proc.pid)))
        assert len(a) == 3 and a == b
    finally:
        _end(proc)


def test_ps_backend_alone():
    """The macOS path, exercised wherever ps exists."""
    proc = _group()
    try:
        ps = PsProcessTable()
        info = ps.info(proc.pid)
        assert info.pgrp == proc.pid and info.session == proc.pid
        assert abs(info.start - time.time()) < 120
        assert len(ps.group_members(proc.pid, info.start)) == 3
    finally:
        _end(proc)
    assert PsProcessTable().info(proc.pid) is None or PsProcessTable().info(proc.pid).zombie


def test_later_start_excludes_reused_pid():
    """A process that started before the keeper cannot be one of its children."""
    table = LinuxProcTable() if os.path.isdir("/proc/self") else PsProcessTable()
    proc = _group()
    try:
        start = table.start_of(proc.pid)
        assert table.group_members(proc.pid, start + 10 ** 7) == []
    finally:
        _end(proc)


def test_ps_line_parsing():
    row = PsProcessTable._parse("  4242  4242 Ss   Mon Dec  1 18:07:15 2026")
    assert row.pid == 4242 and row.pgrp == 4242 and not row.zombie
    assert PsProcessTable._parse("garbage") is None
    assert PsProcessTable._parse(" 77 77 Z+ Tue Dec  2 01:00:00 2026").zombie


def test_zombies_and_other_sessions_excluded():
    class Fixed(processes.ProcessTable):
        unit = "test"

        def info(self, pid):
            return None

        def in_group(self, pgid):
            return [ProcInfo(10, 10, 10, 5.0, False), ProcInfo(11, 10, 10, 6.0, True),
                    ProcInfo(12, 10, 99, 6.0, False), ProcInfo(13, 10, None, 6.0, False)]
    assert Fixed().group_members(10, 5.0) == [10]


def test_default_table_falls_back_to_ps(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert isinstance(processes.default_table(), PsProcessTable)


def test_lock_path_falls_back_to_temp(tmp_path, monkeypatch):
    from conftest import make_settings
    real_isdir = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda p: False if p == "/run/lock" else real_isdir(p))
    s = make_settings(tmp_path, lock_path=None)
    assert s["lock_path"] == os.path.join(tempfile.gettempdir(), "heatguard.lock")
