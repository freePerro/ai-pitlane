"""Mode coordinator — single-writer protocol for ``current_mode.json``.

The coordinator enforces that **one** D52v3 mode runs at a time:

    - ``Coordinator.acquire(mode, run_id)`` writes the active-mode
      record atomically. If another mode already holds the slot the
      call raises :class:`CoordinatorLocked`.
    - ``Coordinator.release(run_id)`` deletes the record iff the
      current holder's ``run_id`` matches. Mismatch raises
      :class:`CoordinatorLockMismatch` — that's a bug in the caller,
      not a routine condition.
    - ``Coordinator.force_release(reason)`` is the supervisor-only
      override. It unlinks the record regardless of holder and logs
      the reason loudly. Use only when a mode has crashed or been
      killed without releasing.
    - ``Coordinator.read()`` returns the :class:`ActiveMode` record
      without acquiring.

Atomicity is achieved via ``os.open(path, O_CREAT | O_EXCL | O_WRONLY)``
— on POSIX this succeeds exactly once across concurrent processes,
giving mutual exclusion without needing ``fcntl``. The lock IS the
file; there is no separate lockfile.

Schema of ``current_mode.json``::

    {
      "mode": "sprint_dispatch",
      "run_id": "sprint_dispatch-20260418T154743123456Z-p12345",
      "started_at": "2026-04-18T15:47:43.551158+00:00",
      "pid": 12345,
      "acquired_by": "hostname"
    }
"""
from __future__ import annotations

import json
import logging
import os
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

DEFAULT_COORDINATOR_PATH = PATHS.current_mode_path


class CoordinatorError(RuntimeError):
    """Base class for coordinator errors."""


class CoordinatorLocked(CoordinatorError):
    """Raised when ``acquire`` is called but another mode already holds
    the slot. The currently-active mode is available as ``.holder``."""

    def __init__(self, holder: ActiveMode) -> None:
        super().__init__(
            f"coordinator is held by mode={holder.mode!r} "
            f"run_id={holder.run_id!r} pid={holder.pid} "
            f"since {holder.started_at}"
        )
        self.holder = holder


class CoordinatorLockMismatch(CoordinatorError):
    """Raised when ``release`` is called with a run_id that doesn't
    match the current holder's run_id."""


@dataclass
class ActiveMode:
    """The record persisted to current_mode.json while a mode owns
    the coordinator."""

    mode: str
    run_id: str
    started_at: str  # ISO-8601 UTC
    pid: int
    acquired_by: str  # hostname

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActiveMode:
        return cls(
            mode=str(data["mode"]),
            run_id=str(data["run_id"]),
            started_at=str(data["started_at"]),
            pid=int(data["pid"]),
            acquired_by=str(data.get("acquired_by", "unknown")),
        )


class Coordinator:
    """File-based exclusive-mode coordinator."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_COORDINATOR_PATH

    # ── read ─────────────────────────────────────────────────────────

    def read(self) -> ActiveMode | None:
        """Return the ActiveMode record, or None if no mode is active.

        Returns None when the file is missing OR is present but
        unparseable/corrupt — callers treat "can't tell who has it" as
        "nobody has it" and will either acquire clean or fail on the
        O_EXCL create if they're wrong.
        """
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("coordinator: read failed at %s: %s", self.path, exc)
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning(
                "coordinator: unparseable JSON at %s — treating as free: %s",
                self.path, exc,
            )
            return None
        try:
            return ActiveMode.from_dict(data)
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning(
                "coordinator: JSON at %s missing required fields: %s",
                self.path, exc,
            )
            return None

    # ── acquire ──────────────────────────────────────────────────────

    def acquire(self, mode: str, run_id: str) -> ActiveMode:
        """Atomically claim the coordinator. Raises CoordinatorLocked
        if another mode already holds it.

        Atomicity: payload is written to a per-PID tmpfile first and
        ``os.fsync``'d, then ``os.link`` publishes the tmpfile as the
        coordinator file. ``os.link`` is atomic on POSIX local FSes and
        fails with ``FileExistsError`` when the target exists — that's
        the mutual-exclusion guarantee. Writing payload BEFORE linking
        closes the zero-byte window a naive ``os.open(O_EXCL) + write``
        would leave if the process died between the two syscalls
        (Gemma dogfood finding H1, 2026-04-18).
        """
        if not mode:
            raise ValueError("mode must be a non-empty string")
        if not run_id:
            raise ValueError("run_id must be a non-empty string")

        record = ActiveMode(
            mode=mode,
            run_id=run_id,
            started_at=datetime.now(timezone.utc).isoformat(),
            pid=os.getpid(),
            acquired_by=socket.gethostname(),
        )
        payload = json.dumps(record.to_dict(), indent=2).encode("utf-8")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Unique-per-attempt tmpfile so concurrent acquirers in the same
        # PID (e.g. pytest xdist workers on one host) don't clobber each
        # other's staging files.
        tmp_path = self.path.with_suffix(
            f".tmp.pid{os.getpid()}.{os.urandom(4).hex()}"
        )
        try:
            fd = os.open(
                tmp_path,
                os.O_CREAT | os.O_TRUNC | os.O_WRONLY,
                0o644,
            )
            try:
                os.write(fd, payload)
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(tmp_path, self.path)
            except FileExistsError:
                holder = self.read()
                if holder is None:
                    # Existing file can't be parsed — present but not a
                    # valid claim. Refuse to clobber; force_release is
                    # the operator tool for this case.
                    raise CoordinatorLocked(
                        ActiveMode(
                            mode="<unparseable>",
                            run_id="<unparseable>",
                            started_at="<unknown>",
                            pid=-1,
                            acquired_by="<unknown>",
                        )
                    ) from None
                raise CoordinatorLocked(holder) from None
        finally:
            # Tmpfile is always cleaned, whether link succeeded, raised,
            # or something else went wrong. ENOENT = someone else already
            # cleaned it, which is fine.
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass
        logger.info(
            "coordinator: acquired mode=%s run_id=%s pid=%d",
            mode, run_id, record.pid,
        )
        return record

    # ── release ──────────────────────────────────────────────────────

    def release(self, run_id: str) -> None:
        """Release the coordinator. The caller's run_id must match the
        current holder's run_id or :class:`CoordinatorLockMismatch` is
        raised.
        """
        if not run_id:
            raise ValueError("run_id must be a non-empty string")
        holder = self.read()
        if holder is None:
            raise CoordinatorLockMismatch(
                f"cannot release: coordinator is not held (run_id={run_id!r})"
            )
        if holder.run_id != run_id:
            raise CoordinatorLockMismatch(
                f"cannot release: current holder run_id={holder.run_id!r} "
                f"does not match caller run_id={run_id!r}"
            )
        try:
            self.path.unlink()
        except FileNotFoundError:
            # Race: someone else released between our read and our
            # unlink. Treat as success — net effect is the same.
            pass
        logger.info(
            "coordinator: released mode=%s run_id=%s",
            holder.mode, holder.run_id,
        )

    # ── supervisor override ──────────────────────────────────────────

    def force_release(self, reason: str) -> ActiveMode | None:
        """Supervisor-only override: unlink the coordinator file
        regardless of current holder. Returns the previous holder if
        one existed, else None.

        Use this only when a mode has died without releasing. The
        ``reason`` is logged at WARNING so the override leaves an
        audit trail.
        """
        if not reason:
            raise ValueError("force_release requires a non-empty reason")
        prior = self.read()
        try:
            self.path.unlink()
        except FileNotFoundError:
            if prior is None:
                return None
        logger.warning(
            "coordinator: FORCE-RELEASE reason=%r prior_mode=%s "
            "prior_run_id=%s prior_pid=%s",
            reason,
            prior.mode if prior else "<none>",
            prior.run_id if prior else "<none>",
            prior.pid if prior else "<none>",
        )
        return prior
