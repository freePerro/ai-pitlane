"""ModeRun — lifecycle base class for orchestrator modes.

Every mode subclasses ModeRun and implements the ``_execute`` hook.
The base class handles state-file persistence, status transitions,
SIGTERM handling, and report-path conventions.

State flow::

    idle ── start() ──► running ── _execute() ──► complete
                              │
                              └── abort() / SIGTERM ──► aborted

State is persisted to
``ai-queue/operations/mode_runs/<mode>-<timestamp>/state.json`` so
a mode-run is inspectable after it completes and so crashed runs
leave a clear post-mortem trail.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from orchestrator.paths import PATHS

logger = logging.getLogger(__name__)

_MODE_RUNS_DIR = PATHS.mode_runs_dir


class ModeStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    COMPLETE = "complete"
    ABORTED = "aborted"
    FAILED = "failed"


@dataclass
class ModeRunState:
    """Persisted mode-run state."""

    mode: str
    run_id: str
    status: ModeStatus = ModeStatus.IDLE
    started_at: datetime | None = None
    finished_at: datetime | None = None
    scope_description: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        if self.started_at:
            d["started_at"] = self.started_at.isoformat()
        if self.finished_at:
            d["finished_at"] = self.finished_at.isoformat()
        return d


class ModeRun(ABC):
    """Base class for orchestrator modes.

    Subclasses override:
      - ``mode_name`` (class attribute) — short kebab-case string
      - ``_execute(self) -> Any`` — the actual work; returns a
        mode-specific result object. The base class handles the
        status transitions + state persistence around this call.
    """

    mode_name: str = "unnamed"

    def __init__(self, scope_description: str = "") -> None:
        self.run_id = self._make_run_id()
        self.state = ModeRunState(
            mode=self.mode_name,
            run_id=self.run_id,
            scope_description=scope_description,
        )
        self.run_dir = _MODE_RUNS_DIR / self.run_id
        self._aborted = False

    # ── per-run handoff paths (D52v3 Phase 3 Slice 3.1 / D65 1A absorb) ──
    #
    # These give each mode-run an isolated task file and sub-beacon so
    # concurrent mode runs cannot clobber each other's handoff artifacts,
    # and Audit+Fix / Sprint Dispatch don't race on the main task file at
    # ``ai-queue/codex_to_claude/current_task.md``. The main file is still
    # written by modes that explicitly opt in (see AuditFixMode's
    # ``use_main_task_file`` kwarg) — the per-run copy is the source of
    # truth for the mode's own audit trail.
    #
    # ``state_file`` is the mode's own one-line beacon (distinct from
    # ``state.json`` which persists the full ModeRunState dataclass).

    @property
    def task_file(self) -> Path:
        """Per-run task handoff file. Isolated from the main queue."""
        return self.run_dir / "current_task.md"

    @property
    def state_file(self) -> Path:
        """Per-run sub-beacon file. Parallels handoff_status.md but
        scoped to this mode-run only."""
        return self.run_dir / "beacon.md"

    def write_sub_beacon(self, text: str) -> None:
        """Write the mode's sub-beacon state. Best-effort; logs loudly
        on failure but does not raise so the mode can continue."""
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(text, encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "mode-run %s: sub-beacon write failed: %s",
                self.run_id, exc,
            )

    def _make_run_id(self) -> str:
        # Microsecond-precision timestamp + PID so two ModeRun
        # instances started in the same wall-clock second don't
        # collide on run_dir (Gemma dogfood finding, 2026-04-18).
        now = time.time()
        ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now))
        micros = int((now - int(now)) * 1_000_000)
        return f"{self.mode_name}-{ts}{micros:06d}Z-p{os.getpid()}"

    def _persist(self) -> None:
        """Write state.json. Best-effort — log loudly on failure
        but don't raise (the mode should keep running if the state
        file is momentarily unwritable)."""
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            (self.run_dir / "state.json").write_text(
                json.dumps(self.state.as_dict(), indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("mode-run %s: state persist failed: %s", self.run_id, exc)

    def start(self) -> Any:
        """Run the mode to completion (or abort/failure). Returns
        the mode-specific result from ``_execute``.

        Registers SIGTERM to set the aborted flag; ``_execute`` is
        expected to poll ``self._aborted`` in long loops.
        """
        self.state.started_at = datetime.now(timezone.utc)
        self.state.status = ModeStatus.RUNNING
        self._persist()

        previous_sigterm = signal.signal(signal.SIGTERM, self._on_sigterm)
        try:
            result = self._execute()
        except Exception as exc:
            self.state.status = ModeStatus.FAILED
            self.state.extra["error"] = f"{type(exc).__name__}: {exc}"
            self.state.finished_at = datetime.now(timezone.utc)
            self._persist()
            logger.error("mode-run %s failed: %s", self.run_id, exc)
            raise
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)

        if self._aborted:
            self.state.status = ModeStatus.ABORTED
        else:
            self.state.status = ModeStatus.COMPLETE
        self.state.finished_at = datetime.now(timezone.utc)
        self._persist()
        return result

    def _on_sigterm(self, signum: int, frame: Any) -> None:
        logger.warning("mode-run %s: SIGTERM received; setting abort flag", self.run_id)
        self._aborted = True

    def abort(self) -> None:
        """Set the abort flag; ``_execute`` is expected to check it
        and wind down at the next checkpoint."""
        self._aborted = True

    @property
    def aborted(self) -> bool:
        return self._aborted

    @abstractmethod
    def _execute(self) -> Any:
        """Do the mode-specific work. Must check ``self.aborted``
        periodically in long loops and return early if set."""
        raise NotImplementedError
