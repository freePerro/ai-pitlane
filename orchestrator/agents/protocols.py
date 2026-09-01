"""Agent protocol ABCs for the mode-picker orchestrator (D52 v3).

Each role (Scanner, Reviewer, Implementer, HaltDetector) has an
abstract base class that defines its contract. Concrete plugins
register themselves via the `@register()` decorator in
``tgd/tools/orchestrator/agents/__init__.py`` and are resolved by
``resolve()`` at mode-startup time.

This module defines ONLY the protocols + shared dataclasses. No
concrete implementations live here.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

Severity = Literal["blocker", "high", "medium", "low", "nit"]
VerdictLabel = Literal["accept", "redo", "blocked"]

# Derive from the Literal so counts_by_severity can't drift from
# Severity when new levels are added (dogfood finding, 2026-04-18).
_SEVERITY_VALUES: tuple[str, ...] = Severity.__args__  # type: ignore[attr-defined]


@dataclass
class Finding:
    """A single issue observed by a Scanner."""

    severity: Severity
    category: str
    description: str
    fix: str = ""
    file: str = ""
    line: str = ""
    source: str = ""  # kind of the scanner that emitted this finding

    def as_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "description": self.description,
            "fix": self.fix,
            "file": self.file,
            "line": self.line,
            "source": self.source,
        }


@dataclass
class FindingsReport:
    """A scan's output: a list of findings plus metadata.

    Note on `scanner_error` vs generic `error`: the name is
    deliberately specific. A FindingsReport can carry an empty
    findings list for many reasons (clean scope, scanner skipped
    due to scope mismatch, LLM endpoint down). `scanner_error`
    names exactly the scanner-infrastructure-failure case and
    distinguishes it from "no findings but scan ran fine" — using
    generic `error` would lose that distinction (dogfood note
    2026-04-18).
    """

    findings: list[Finding] = field(default_factory=list)
    scanner_kind: str = ""
    scope_description: str = ""
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: datetime | None = None
    pass_counts: dict[str, int] = field(default_factory=dict)
    scanner_error: str | None = None
    # What the call cost, when the scanner spent a model on it — see
    # ``Verdict.usage`` for the shape. ``None`` means nothing was metered.
    usage: dict | None = None

    def counts_by_severity(self) -> dict[Severity, int]:
        """Return a mapping from severity → count. Initialized from
        `Severity.__args__` so this method can't silently miss a new
        level if `Severity` is extended (dogfood fix 2026-04-18)."""
        out: dict[Severity, int] = {sev: 0 for sev in _SEVERITY_VALUES}  # type: ignore[misc]
        for f in self.findings:
            sev = f.severity
            if sev in out:
                out[sev] += 1
        return out

    def __len__(self) -> int:
        return len(self.findings)


@dataclass
class ScanScope:
    """Describes what a Scanner should look at.

    Exactly one of ``files``, ``directory``, ``commit_sha``, or
    ``glob`` should be non-default. A scanner receives a ScanScope
    and resolves it to concrete input per its own semantics — some
    scanners may expand a directory into a per-file sweep, others
    may treat it as a single context.

    The ``execution_context`` field allows scanners to resolve paths
    correctly when operating on external repositories. If provided,
    scanners should use execution_context.get_scan_base() as the
    root for relative paths rather than assuming PATHS.workspace_root.
    """

    files: list[Path] = field(default_factory=list)
    directory: Path | None = None
    commit_sha: str | None = None
    glob: str | None = None
    execution_context: ExecutionContext | None = None

    def __post_init__(self) -> None:
        """Validate that at least one source is populated — an
        empty ScanScope silently returning zero findings is a
        silent-failure class we don't want (dogfood fix 2026-04-18)."""
        if not any((self.files, self.directory, self.commit_sha, self.glob)):
            raise ValueError(
                "ScanScope requires at least one of: files, directory, "
                "commit_sha, glob (all were empty/None)"
            )

    def describe(self) -> str:
        """Human-readable one-line summary."""
        if self.commit_sha:
            return f"commit {self.commit_sha[:12]}"
        if self.files:
            return f"{len(self.files)} file(s): " + ", ".join(
                str(p) for p in self.files[:3]
            ) + ("..." if len(self.files) > 3 else "")
        if self.directory:
            return f"directory {self.directory}"
        if self.glob:
            return f"glob {self.glob}"
        return "empty scope"

    def iter_files(
        self,
        *,
        extensions: set[str] | tuple[str, ...] | list[str] | None = None,
        recursive: bool = True,
        include_dirs: bool = False,
        base: Path | None = None,
    ) -> list[Path]:
        """Resolve this scope into concrete paths for scanner plugins.

        ``commit_sha`` scopes intentionally return an empty list: commit-based
        scanners usually need git diff/show semantics, not filesystem paths.
        """
        scan_base = base or (
            self.execution_context.get_scan_base()
            if self.execution_context else Path.cwd()
        )
        suffixes = None
        if extensions is not None:
            suffixes = {
                ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                for ext in extensions
            }

        def allowed(path: Path) -> bool:
            if path.is_dir():
                return include_dirs
            if not path.is_file():
                return False
            return suffixes is None or path.suffix.lower() in suffixes

        candidates: list[Path] = []
        for item in self.files:
            candidate = item if item.is_absolute() else scan_base / item
            if allowed(candidate):
                candidates.append(candidate)

        if self.directory:
            directory = (
                self.directory
                if self.directory.is_absolute()
                else scan_base / self.directory
            )
            if directory.is_dir():
                iterator = directory.rglob("*") if recursive else directory.iterdir()
                for child in sorted(iterator):
                    if allowed(child):
                        candidates.append(child)

        if self.glob:
            for match in sorted(scan_base.glob(self.glob)):
                if allowed(match):
                    candidates.append(match)

        seen: set[Path] = set()
        out: list[Path] = []
        for path in candidates:
            try:
                key = path.resolve()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            out.append(path)
        return out


@dataclass
class Verdict:
    """A Reviewer's decision on a commit."""

    verdict: VerdictLabel
    reason: str = ""
    redo_scope: str = ""
    next_task_scope: str = ""
    next_task_subject: str = ""
    q_block_body: str = ""
    scanner_findings: list[FindingsReport] = field(default_factory=list)
    # The metered cost of producing this verdict, recorded by the plugin
    # that paid it and copied onto ``NodeOutput.usage`` by the runtime.
    # One shape for every role (2026-09-01): ``model``, ``provider``,
    # ``input_tokens``, ``output_tokens``, ``finish_reason``, ``cost_usd``,
    # ``source`` (server | cli | estimate | aggregate). A dataclass field,
    # not an attribute set after construction — ``asdict`` drops those, which
    # is how ``cli_review``'s cost went missing from every state.json.
    usage: dict | None = None


@dataclass
class ImplementerResult:
    """An Implementer's outcome after executing a task."""

    success: bool
    commit_sha: str | None = None
    error: str | None = None
    files_touched: list[Path] = field(default_factory=list)
    #: Which model ran, how much of its context window the prompt filled,
    #: what it has cost. Optional so every implementer written before this
    #: is unaffected; populated by nodes that can measure it.
    session: dict | None = None
    # Same shape as ``Verdict.usage``; the runtime derives it from ``session``
    # when an implementer reports only that.
    usage: dict | None = None


@dataclass
class SystemState:
    """Snapshot of loop state passed to HaltDetectors."""

    beacon_state: str
    beacon_blocker: str
    beacon_updated_at: datetime | None = None
    recent_commits: list[tuple[str, str]] = field(default_factory=list)
    active_processes: list[str] = field(default_factory=list)
    # ERG-1 / CQ-2: what THIS run observed, as ``(node_id, message)``.
    # The beacon describes the loop between runs; a node that failed inside
    # the current run never reaches it, so a detector reading only the
    # beacon is blind to the failure happening around it. Optional with a
    # safe default, so every detector written before this is unaffected.
    node_failures: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class HaltSignal:
    """A HaltDetector's output when it fires."""

    detector_kind: str
    severity: Severity
    reason: str
    arbitration_file: str | None = None  # relative to ai-queue/orchestrator_status/
    # ERG-1: machine-readable classification, so an unattended run comes back
    # as a *labeled* halt rather than a wall of prose. Optional with safe
    # defaults, so every existing detector keeps working unchanged.
    category: str = "unknown"
    retryable: bool = False

    def to_dict(self) -> dict:
        """JSON-ready form. A halt that cannot be serialized cannot be
        reported by anything that is not already in this process."""
        return {
            "detector_kind": self.detector_kind,
            "severity": self.severity,
            "reason": self.reason,
            "arbitration_file": self.arbitration_file,
            "category": self.category,
            "retryable": self.retryable,
        }


@dataclass
class ExecutionContext:
    """First-class execution context for graph runs.

    Passed through graph runtime to ensure scanners, implementers,
    and reviewers operate on the correct repository and can
    distinguish orchestrator state location from target repo location.

    Fields:
    - target_repo: Path to the external repository being scanned/modified,
      or None for default (typically PATHS.workspace_root).
    - orchestrator_workspace: Path to the orchestrator's persistent state
      (ai-queue/, projects/, etc).
    - scan_base: Computed at runtime: target_repo if set, else
      orchestrator_workspace. Use this in scanners to resolve
      relative paths.
    """

    target_repo: Path | None = None
    orchestrator_workspace: Path | None = None

    def get_scan_base(self) -> Path:
        """Return the effective base directory for scans.

        Prefers target_repo if set, falls back to orchestrator_workspace,
        falls back to current working directory.
        """
        if self.target_repo:
            return self.target_repo
        if self.orchestrator_workspace:
            return self.orchestrator_workspace
        return Path.cwd()


@dataclass(frozen=True)
class ForEachItem:
    """One logical item in a DAG-safe foreach batch.

    ``scan_mode``/``scan_path`` are optional conventions the runtime
    understands for scanner nodes. Other node kinds receive the full item
    in their execution metadata and can decide how to use it.
    """

    index: int
    value: Any
    label: str = ""
    scan_mode: str | None = None
    scan_path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ForEachBatch:
    """A finite set of items to fan out across a downstream DAG segment."""

    items: list[ForEachItem] = field(default_factory=list)
    source: str = ""
    item_key: str = "item"
    metadata: dict[str, Any] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class ForEachItemResult:
    """One downstream execution result produced for a ForEachItem."""

    item: ForEachItem
    output: Any = None
    error: str | None = None
    duration_seconds: float = 0.0


@dataclass(frozen=True)
class ForEachResultBatch:
    """Fan-in result for a node executed once per ForEachItem."""

    node_id: str
    source_batch: str = ""
    results: list[ForEachItemResult] = field(default_factory=list)
    error_mode: str = "collect_errors"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def successes(self) -> list[ForEachItemResult]:
        return [r for r in self.results if not r.error]

    @property
    def errors(self) -> list[ForEachItemResult]:
        return [r for r in self.results if r.error]


class Scanner(ABC):
    """A Scanner reads code and emits findings. Zero side effects —
    no commits, no beacon flips, no file writes outside the report
    channel. Must not run longer than its configured timeout.
    """

    kind: str = ""  # set at registration time by @register decorator

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict describing this kind's config fields.

        Default is permissive ({} properties, additionalProperties
        allowed). Plugins override to declare strict fields the
        dashboard renders as a form. Return a schema with a top-
        level ``"$widget": "<plugin>.widget.js"`` key to tell the
        dashboard to load a custom widget instead of auto-rendering.
        """
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def scan(self, scope: ScanScope) -> FindingsReport:
        """Scan the scope and return a FindingsReport.

        On error the Scanner MUST return a FindingsReport with
        ``scanner_error`` populated rather than raising; modes may
        run multiple scanners and one failure should not kill the
        others.
        """
        raise NotImplementedError


class Reviewer(ABC):
    """A Reviewer examines a just-landed commit and emits a Verdict.
    May invoke Scanners internally for defense-in-depth. Must
    respect its configured timeout.
    """

    kind: str = ""

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict for this kind's config. See Scanner.config_schema."""
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def review(
        self,
        head_sha: str,
        task_md_path: Path,
        scan_results: list[FindingsReport] | None = None,
    ) -> Verdict:
        """Return a Verdict. May be `accept`, `redo`, or `blocked`.

        On unrecoverable infrastructure error (endpoint down,
        malformed response) the Reviewer SHOULD return
        ``Verdict(verdict='blocked', reason='<specific failure>')``
        and let the mode decide how to surface the halt.
        """
        raise NotImplementedError


class Implementer(ABC):
    """An Implementer executes a task and produces exactly one
    commit. Must use explicit-staging ``git add <files>`` (never
    ``-A`` or ``.``). Must flip beacon state to a ready-for-review
    equivalent when done, or to blocked with a specific reason on
    failure.
    """

    kind: str = ""

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict for this kind's config. See Scanner.config_schema."""
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def run(
        self,
        task_md_path: Path,
        beacon_state: dict[str, Any],
    ) -> ImplementerResult:
        """Execute the task. Returns an ImplementerResult."""
        raise NotImplementedError


class HaltDetector(ABC):
    """A HaltDetector checks system state periodically and fires a
    HaltSignal when it observes an invariant violation. If fired,
    the mode should write the signal's arbitration file and pause.
    """

    kind: str = ""

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict for this kind's config. See Scanner.config_schema."""
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def tick(self, state: SystemState) -> HaltSignal | None:
        """Return a HaltSignal if a halt is warranted, else None."""
        raise NotImplementedError


# ── PO-1: Supervisor role ──────────────────────────────────────────


@dataclass(frozen=True)
class SupervisorClassification:
    """Result of a Supervisor's beacon-state classification."""

    verdict: str                        # "HEALTHY" | "STUCK_RECOVERABLE" | "STUCK_NEEDS_HUMAN" | "UNKNOWN"
    action: str                         # "noop" | "unblock" | "alert"
    reason: str
    recovery_state: str | None = None
    matched_commit_sha: str | None = None

    @classmethod
    def from_classifier_result(cls, c: Any) -> SupervisorClassification:
        """Map a ``supervisor_classifier.Classification`` (with Enum
        ``.verdict``/``.action`` attributes) into the Protocol's
        stringly-typed ``SupervisorClassification``."""
        return cls(
            verdict=c.verdict.value,
            action=c.action.value,
            reason=c.reason,
            recovery_state=c.recovery_state,
            matched_commit_sha=c.matched_commit_sha,
        )


class Supervisor(ABC):
    """Classifies beacon state. Pluggable per-project — swap the
    default deterministic-Python supervisor for a Cerebras/Claude/
    custom one via project config."""

    kind: str = ""

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict for this kind's config. See Scanner.config_schema."""
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def classify(
        self,
        beacon_text: str,
        git_log_subjects: list[tuple[str, str]],
        journalctl_tail: list[str],
        now_utc: datetime,
        config: dict,
    ) -> SupervisorClassification:
        """Return a classification. Implementations MAY read ``config``
        for per-instance tuning; plugins that don't need config can
        ignore it."""
        raise NotImplementedError


# ── PO-2: Router role ──────────────────────────────────────────


@dataclass(frozen=True)
class Task:
    """A work unit routed to an implementer by a Router."""

    task_md_path: Path
    file_paths: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)


class Router(ABC):
    """Picks which implementer should handle a task. Framework-grade
    pluggable: default is rule-based; LLM-based / random / custom
    routers plug in via @register("router", ...)."""

    kind: str = ""

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict for this kind's config. See Scanner.config_schema."""
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def route(
        self, task: Task, available: list[str], config: dict,
    ) -> str:
        """Return the kind (string) of implementer that should handle
        ``task``. Must return a value present in ``available`` (the
        list of implementer kinds currently registered). Raising
        ValueError is the correct way to reject malformed configs or
        unsatisfiable routes."""
        raise NotImplementedError


# ── PO-6: BudgetEnforcer role ──────────────────────────────────────


class BudgetExceededError(RuntimeError):
    """Raised by GraphRuntime when an enforcer's ``check_before_call``
    returns ``allow=False``. Carries the enforcer's reason + optional
    fallback_kind so the caller can surface a user-facing message and
    consider retrying with a cheaper plugin (soft-cap pattern)."""

    def __init__(self, reason: str, fallback_kind: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.fallback_kind = fallback_kind


@dataclass(frozen=True)
class BudgetDecision:
    """One enforcer's verdict on whether a node may run.

    Multi-enforcer evaluation uses first-denial-wins: the first enforcer
    that returns ``allow=False`` blocks the call and its ``reason`` +
    ``fallback_kind`` propagate. When every enforcer allows, the
    evaluator returns ``BudgetDecision(allow=True)``.

    ``fallback_kind`` is a soft-cap affordance — the enforcer can
    suggest a cheaper implementer kind the caller could retry with;
    None means "no fallback, just deny."
    """

    allow: bool
    reason: str = ""
    fallback_kind: str | None = None


class BudgetEnforcer(ABC):
    """Pluggable spend + dispatch enforcement. Plugins register under
    role ``"budget_enforcer"``. A project graph can configure multiple
    enforcers; the evaluator runs them in order and stops at the first
    deny. Free calls (``estimated_cost_usd <= 0``) short-circuit to
    allow — otherwise a zero-budget project cannot run free local
    plugins (Doug decision 2026-04-18, locked in plan-o rev 5).

    Every enforcer plugin implements four methods:

    - ``check_before_call`` — pre-execution veto; returns BudgetDecision.
    - ``record_after_call`` — post-execution accounting; errors are
      logged but never raised (one enforcer's bookkeeping hiccup must
      not abort the dispatch).
    - ``get_spend_today`` — read-only spend snapshot for the dashboard.
    - ``get_budget_today`` — read-only cap snapshot for the dashboard.
    """

    kind: str = ""

    @classmethod
    def config_schema(cls) -> dict:
        """JSON-Schema dict for this kind's config. See Scanner.config_schema."""
        return {"type": "object", "properties": {}, "additionalProperties": True}

    @abstractmethod
    def check_before_call(
        self, node: Any, estimated_cost_usd: float, config: dict,
    ) -> BudgetDecision:
        """Return allow/deny for this node's impending execution.

        ``node`` is the graph node being invoked (exposes ``.kind`` and
        ``.role`` at minimum). Plugins should short-circuit on
        ``estimated_cost_usd <= 0`` to allow (free-call discipline)."""
        raise NotImplementedError

    @abstractmethod
    def record_after_call(
        self, node: Any, actual_cost_usd: float, latency_ms: int, config: dict,
    ) -> None:
        """Persist the spend / dispatch tick for this node. Must not
        raise on any ordinary failure path — bookkeeping errors are
        logged by the evaluator, not propagated."""
        raise NotImplementedError

    @abstractmethod
    def get_spend_today(self, config: dict) -> dict:
        """Read-only snapshot of today's spend for dashboard rendering.

        Shape is plugin-defined; common keys: ``total_usd``,
        ``by_provider``, ``by_node``, ``dispatches_today``."""
        raise NotImplementedError

    @abstractmethod
    def get_budget_today(self, config: dict) -> dict:
        """Read-only snapshot of today's configured cap(s)."""
        raise NotImplementedError
