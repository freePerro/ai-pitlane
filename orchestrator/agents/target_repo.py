"""Where a node does its work: resolving the target repository.

An implementer's *target repo* is not always the orchestrator's own tree.
Pointing a node at an external checkout is how a graph does real work
without committing into the engine that is running it — and it is how
a scratch repository is used.

The channel already exists: the runtime spreads `trigger.metadata` into
`beacon_state`, so a launch carrying `repo_path` reaches every node, and
`work_order_picker` emits the same key.

**Three implementers already resolved this, three different ways**, and the
differences are real rather than accidental:

* `gemma_local` commits, so it needs a *git working tree*, and it has a
  sensible default — the orchestrator's own repo.
* `gemma_staging` and the staged specialists write into
  `<repo>/ai-queue/staged/`, never commit, and have no default — a staging
  root has to be told where it is, and need not be a git tree at all.

So this is one function with the contract spelled out per caller, not one
behaviour imposed on all of them. Collapsing them into a single rule would
have given `gemma_staging` a default it never had, or demanded a `.git` of a
directory that legitimately has none.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def resolve_target_repo(
    beacon_state: dict[str, Any],
    *,
    default: Path | None = None,
    require_git: bool = False,
    label: str = "this node",
) -> tuple[Path | None, str | None]:
    """Resolve where a node should work. Returns ``(repo_root, error)``.

    Exactly one of the two is ``None``. Callers return the error verbatim as
    an ``ImplementerResult.error`` rather than raising, because a
    misconfigured path is the operator's mistake to read, not a crash.

    Args:
        beacon_state: the runtime's per-node dict; ``repo_path`` is read.
        default: used when ``repo_path`` is absent. ``None`` makes the
            override mandatory.
        require_git: demand a git working tree. Nodes that commit must;
            nodes that only stage files must not, because a staging target
            is legitimately not a repository.
        label: names the node in the error, so an operator reading a run
            log knows which one refused.
    """
    override = beacon_state.get("repo_path")
    if not override:
        if default is None:
            return None, f"beacon_state.repo_path is required for {label}"
        return default, None

    candidate = Path(str(override)).expanduser()
    if not candidate.is_absolute():
        return None, (
            f"beacon_state.repo_path {candidate} is not an absolute path "
            f"({label})"
        )
    if require_git:
        if not (candidate / ".git").exists():
            return None, (
                f"beacon_state.repo_path {candidate} is not a git working "
                f"tree, and {label} commits its work"
            )
    elif not candidate.is_dir():
        return None, (
            f"beacon_state.repo_path {candidate} is not an existing "
            f"directory ({label})"
        )
    return candidate, None
