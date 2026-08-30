"""Start / stop the orchestrator-watchdog systemd user unit from the dashboard.

Three pure-function handlers that shell out to `systemctl --user`.
Any non-zero exit is surfaced verbatim so failures are visible in the
UI instead of silently no-op'ing. The unit name is hard-coded — no
user input ever flows into the subprocess.
"""
from __future__ import annotations

import json
import os
import signal
import logging
import socket
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# The watchdog's own control socket. This used to live in
# dashboard_api/launch.py and was borrowed from here, but launch.py no
# longer speaks to any daemon (plans/0003, Option E) — it starts graph runs
# in transient systemd units instead. Managing the WATCHDOG is the only
# remaining reason to open this socket, and that is this module's job, so
# the client lives here now.
#
# It goes when the watchdog does.
_SOCKET_PATH = Path(
    os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
) / "orchestrator.sock"


def _call_watchdog(cmd: dict) -> dict:
    """Send one JSON line to the watchdog and read one back.

    Raises ConnectionError when the socket is absent or unreachable, which
    for this module is meaningful information: it is how "the daemon is not
    running" is detected.
    """
    if not _SOCKET_PATH.exists():
        raise ConnectionError(f"watchdog socket not present at {_SOCKET_PATH}")

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(5.0)
    try:
        sock.connect(str(_SOCKET_PATH))
        sock.sendall((json.dumps(cmd) + "\n").encode("utf-8"))
        buf = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
        if not buf:
            raise ConnectionError("empty response from watchdog")
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    finally:
        sock.close()

_UNIT = "orchestrator-watchdog.service"
_SYSTEMCTL = ["systemctl", "--user"]
_TIMEOUT_S = 15


def _json(status: int, payload: dict) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _run(action: str) -> tuple[int, dict, bytes]:
    """Invoke ``systemctl --user <action> <unit>``. Returns JSON with
    the action, exit code, and captured stdout/stderr so the UI can
    display the real error if systemd refuses."""
    assert action in ("start", "stop", "restart", "status", "is-active", "is-enabled")
    try:
        proc = subprocess.run(
            [*_SYSTEMCTL, action, _UNIT],
            capture_output=True, text=True,
            timeout=_TIMEOUT_S, check=False,
        )
    except FileNotFoundError:
        return _json(500, {"error": "systemctl not found on PATH"})
    except subprocess.TimeoutExpired:
        return _json(504, {"error": f"systemctl {action} timed out"})

    return _json(200 if proc.returncode == 0 else 500, {
        "action": action,
        "exit_code": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    })


def start_watchdog() -> tuple[int, dict, bytes]:
    return _run("start")


def stop_watchdog() -> tuple[int, dict, bytes]:
    # Primary path: systemd-managed watchdog.
    unit_status, _, unit_body = _run("stop")
    unit_payload = json.loads(unit_body.decode("utf-8"))

    # Fallback path: manually-started watchdog process listening on the
    # dashboard socket (e.g. `python -m orchestrator.watchdog`).
    socket_payload: dict
    try:
        socket_payload = _call_watchdog({"cmd": "stop"})
    except Exception as exc:  # noqa: BLE001 - surfaced in response payload
        socket_payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    unit_ok = unit_status == 200 and unit_payload.get("exit_code") == 0
    socket_ok = socket_payload.get("ok") is True

    payload = {
        "ok": unit_ok or socket_ok,
        "unit_stop": unit_payload,
        "socket_stop": socket_payload,
    }
    return _json(200 if payload["ok"] else 500, payload)


def unit_status() -> tuple[int, dict, bytes]:
    """GET /api/watchdog/unit-status — is-active + is-enabled.

    is-active exit codes: 0 = active, 3 = inactive/failed, >0 = inactive.
    is-enabled exit codes: 0 = enabled, 1 = disabled/linked-runtime.
    Both non-zero exits are not errors here — they're the state we're reporting.
    """
    out: dict = {"unit": _UNIT}
    try:
        a = subprocess.run(
            [*_SYSTEMCTL, "is-active", _UNIT],
            capture_output=True, text=True, timeout=_TIMEOUT_S, check=False,
        )
        out["is_active"]  = a.stdout.strip() or ("unknown" if a.returncode else "")
        out["active_exit"] = a.returncode
        e = subprocess.run(
            [*_SYSTEMCTL, "is-enabled", _UNIT],
            capture_output=True, text=True, timeout=_TIMEOUT_S, check=False,
        )
        out["is_enabled"] = e.stdout.strip() or ("unknown" if e.returncode else "")
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        return _json(500, {"error": f"systemctl query failed: {exc}"})
    return _json(200, out)


def _list_watchdog_processes() -> tuple[list[dict[str, Any]], str | None]:
    """Return running watchdog processes as [{pid, cmd}, ...]."""
    try:
        proc = subprocess.run(
            ["ps", "-eo", "pid=,args="],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        return [], f"process listing failed: {exc}"

    if proc.returncode != 0:
        return [], f"process listing failed: rc={proc.returncode}"

    out: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        parts = raw.split(None, 1)
        if len(parts) != 2:
            continue
        pid_s, cmd = parts
        if "pgrep -af" in cmd:
            continue
        if "orchestrator.watchdog" not in cmd:
            continue
        if "-m orchestrator.watchdog" not in cmd:
            continue
        if "python" not in cmd:
            continue
        try:
            pid = int(pid_s)
        except ValueError:
            continue
        out.append({"pid": pid, "cmd": cmd})
    return out, None


def check_watchdog() -> tuple[int, dict, bytes]:
    """GET /api/watchdog/check — combined watchdog diagnostics.

    Reports systemd unit state, dashboard-socket status, and currently
    running watchdog processes so operators can quickly spot drift
    (e.g., multiple manual watchdogs, dead socket, systemd mismatch).
    """
    systemd_status_code, _, systemd_body = unit_status()
    systemd_payload = json.loads(systemd_body.decode("utf-8"))

    socket_payload: dict[str, Any]
    socket_reachable = False
    try:
        socket_payload = _call_watchdog({"cmd": "status"})
        socket_reachable = socket_payload.get("ok") is True
    except Exception as exc:  # noqa: BLE001
        socket_payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    procs, proc_error = _list_watchdog_processes()
    process_count = len(procs)

    issues: list[str] = []
    if not socket_reachable:
        issues.append("watchdog socket unreachable")
    if process_count == 0:
        issues.append("no watchdog process detected")
    if process_count > 1:
        issues.append(f"multiple watchdog processes detected ({process_count})")
    if systemd_status_code != 200:
        issues.append("systemd status query failed")

    payload = {
        "ok": len(issues) == 0,
        "issues": issues,
        "systemd": systemd_payload,
        "socket": socket_payload,
        "processes": {
            "count": process_count,
            "items": procs,
            "error": proc_error,
        },
    }
    return _json(200 if payload["ok"] else 500, payload)


def stop_orphan_watchdogs() -> tuple[int, dict, bytes]:
    """POST /api/watchdog/stop-orphans — terminate duplicate manual watchdogs.

    Keeps the lowest PID process as the presumed primary and sends SIGTERM to
    extras. This is intentionally conservative: if there is only one process,
    it does nothing.
    """
    procs, error = _list_watchdog_processes()
    if error:
        return _json(500, {"ok": False, "error": error})
    victims = sorted(procs, key=lambda item: item["pid"])[1:]
    killed: list[int] = []
    errors: list[str] = []
    for proc in victims:
        pid = int(proc["pid"])
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except OSError as exc:
            errors.append(f"{pid}: {exc}")
    return _json(200 if not errors else 500, {
        "ok": not errors,
        "kept": sorted(procs, key=lambda item: item["pid"])[:1],
        "terminated": killed,
        "errors": errors,
    })


def journal_tail(lines: int = 80) -> tuple[int, dict, bytes]:
    """GET /api/watchdog/journal — recent systemd user journal lines."""
    safe_lines = max(1, min(int(lines or 80), 500))
    try:
        proc = subprocess.run(
            ["journalctl", "--user", "-u", _UNIT, "-n", str(safe_lines), "--no-pager"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        return _json(500, {"error": "journalctl not found on PATH"})
    except subprocess.TimeoutExpired:
        return _json(504, {"error": "journalctl timed out"})
    return _json(200 if proc.returncode == 0 else 500, {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "lines": proc.stdout.splitlines(),
        "stderr": proc.stderr.strip(),
    })
