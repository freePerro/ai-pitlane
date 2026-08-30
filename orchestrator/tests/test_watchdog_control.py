"""Tests for the systemctl --user wrapper handlers."""
from __future__ import annotations

import json
import os
import subprocess
from unittest.mock import MagicMock


from orchestrator.dashboard_api import watchdog_control as wc


def test_start_calls_systemctl_start(monkeypatch):
    captured = {}

    def fake_run(cmd, capture_output, text, timeout, check):
        captured["cmd"] = cmd
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    status, _, body = wc.start_watchdog()
    assert status == 200
    assert captured["cmd"] == [
        "systemctl", "--user", "start", "orchestrator-watchdog.service",
    ]
    assert json.loads(body)["exit_code"] == 0


def test_stop_calls_systemctl_stop(monkeypatch):
    captured = {}

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        wc, "_call_watchdog", lambda _cmd: {"ok": False, "error": "down"},
    )
    status, _, _ = wc.stop_watchdog()
    assert status == 200
    assert captured["cmd"][2] == "stop"


def test_start_surfaces_nonzero_exit(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: MagicMock(
        returncode=5, stdout="", stderr="Unit not found.",
    ))
    status, _, body = wc.start_watchdog()
    assert status == 500
    payload = json.loads(body)
    assert payload["exit_code"] == 5
    assert "Unit not found" in payload["stderr"]


def test_start_returns_500_if_systemctl_missing(monkeypatch):
    def raise_fnf(*a, **kw):
        raise FileNotFoundError()

    monkeypatch.setattr(subprocess, "run", raise_fnf)
    status, _, body = wc.start_watchdog()
    assert status == 500
    assert "systemctl not found" in json.loads(body)["error"]


def test_start_returns_504_on_timeout(monkeypatch):
    def raise_timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="systemctl", timeout=15)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    status, _, body = wc.start_watchdog()
    assert status == 504
    assert "timed out" in json.loads(body)["error"]


def test_unit_status_returns_both_flags(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[2] == "is-active":
            return MagicMock(returncode=0, stdout="active\n", stderr="")
        if cmd[2] == "is-enabled":
            return MagicMock(returncode=0, stdout="linked\n", stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    status, _, body = wc.unit_status()
    assert status == 200
    payload = json.loads(body)
    assert payload["is_active"] == "active"
    assert payload["is_enabled"] == "linked"
    # Confirmed we queried both flags + no extra subprocess calls.
    assert [c[2] for c in calls] == ["is-active", "is-enabled"]


def test_check_watchdog_healthy(monkeypatch):
    def fake_run(cmd, **kw):
        action = cmd[2] if len(cmd) >= 3 and cmd[0] == "systemctl" else ""
        if action == "is-active":
            return MagicMock(returncode=0, stdout="active\n", stderr="")
        if action == "is-enabled":
            return MagicMock(returncode=0, stdout="enabled\n", stderr="")
        if cmd[:2] == ["ps", "-eo"]:
            return MagicMock(
                returncode=0,
                stdout="1234 .venv/bin/python -m orchestrator.watchdog\n",
                stderr="",
            )
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        wc, "_call_watchdog",
        lambda _cmd: {"ok": True, "active_project": "default", "active_runs": 0},
    )

    status, _, body = wc.check_watchdog()
    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["issues"] == []
    assert payload["processes"]["count"] == 1


def test_check_watchdog_flags_duplicate_processes(monkeypatch):
    def fake_run(cmd, **kw):
        action = cmd[2] if len(cmd) >= 3 and cmd[0] == "systemctl" else ""
        if action == "is-active":
            return MagicMock(returncode=0, stdout="active\n", stderr="")
        if action == "is-enabled":
            return MagicMock(returncode=0, stdout="enabled\n", stderr="")
        if cmd[:2] == ["ps", "-eo"]:
            return MagicMock(
                returncode=0,
                stdout=(
                    "1234 .venv/bin/python -m orchestrator.watchdog\n"
                    "1235 .venv/bin/python -m orchestrator.watchdog\n"
                ),
                stderr="",
            )
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        wc, "_call_watchdog",
        lambda _cmd: {"ok": True, "active_project": "default", "active_runs": 0},
    )

    status, _, body = wc.check_watchdog()
    payload = json.loads(body)
    assert status == 500
    assert payload["ok"] is False
    assert "multiple watchdog processes detected (2)" in payload["issues"]


def test_check_watchdog_flags_socket_unreachable(monkeypatch):
    def fake_run(cmd, **kw):
        action = cmd[2] if len(cmd) >= 3 and cmd[0] == "systemctl" else ""
        if action == "is-active":
            return MagicMock(returncode=3, stdout="inactive\n", stderr="")
        if action == "is-enabled":
            return MagicMock(returncode=0, stdout="enabled\n", stderr="")
        if cmd[:2] == ["ps", "-eo"]:
            return MagicMock(returncode=0, stdout="", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    def _boom(_cmd):
        raise ConnectionError("watchdog socket not present")

    monkeypatch.setattr(wc, "_call_watchdog", _boom)
    status, _, body = wc.check_watchdog()
    payload = json.loads(body)
    assert status == 500
    assert payload["ok"] is False
    assert "watchdog socket unreachable" in payload["issues"]
    assert "no watchdog process detected" in payload["issues"]


def test_stop_returns_200_when_socket_stop_succeeds_even_if_systemd_stop_fails(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: MagicMock(
        returncode=5, stdout="", stderr="not managed by systemd",
    ))
    monkeypatch.setattr(
        wc, "_call_watchdog", lambda _cmd: {"ok": True, "stopping": True},
    )
    status, _, body = wc.stop_watchdog()
    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["socket_stop"]["ok"] is True


def test_stop_returns_500_when_both_systemd_and_socket_stop_fail(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: MagicMock(
        returncode=5, stdout="", stderr="not managed by systemd",
    ))
    def _boom(_cmd):
        raise ConnectionError("socket missing")

    monkeypatch.setattr(wc, "_call_watchdog", _boom)
    status, _, body = wc.stop_watchdog()
    payload = json.loads(body)
    assert status == 500
    assert payload["ok"] is False
    assert "socket missing" in payload["socket_stop"]["error"]


def test_stop_orphan_watchdogs_keeps_lowest_pid(monkeypatch):
    killed: list[int] = []
    monkeypatch.setattr(wc, "_list_watchdog_processes", lambda: ([
        {"pid": 10, "cmd": "python -m orchestrator.watchdog"},
        {"pid": 11, "cmd": "python -m orchestrator.watchdog"},
        {"pid": 12, "cmd": "python -m orchestrator.watchdog"},
    ], None))
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))

    status, _, body = wc.stop_orphan_watchdogs()
    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["kept"][0]["pid"] == 10
    assert killed == [11, 12]


def test_journal_tail_caps_lines_and_returns_output(monkeypatch):
    captured = {}

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        return MagicMock(returncode=0, stdout="a\nb\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    status, _, body = wc.journal_tail(9999)
    payload = json.loads(body)
    assert status == 200
    assert captured["cmd"][5] == "500"
    assert payload["lines"] == ["a", "b"]
