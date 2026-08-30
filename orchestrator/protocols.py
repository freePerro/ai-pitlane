"""Sender/catcher protocol registry.

A protocol is a tiny dict declaring (a) when it applies, (b) the shape
the sender presents to the LLM, and (c) the rules the catcher uses to
validate the LLM's response. Sender and catcher both reference the same
``protocol_id`` in their node config — no direct coupling, no runtime
negotiation. RFC-1958-style: intelligence in the endpoints, the contract
is data, dumb pipes between.

Adding a new protocol = adding an entry here. Sender and catcher pick
it up automatically by id.
"""
from __future__ import annotations

from typing import Any


# Conditions a sender / catcher checks against the work-order body.
# A protocol's ``applies_when`` field names one of these.
CONDITIONS = {
    "context_window_in_wo": lambda wo_text: (
        "<!-- BEGIN smart_grep context_window -->" in wo_text
    ),
    "always": lambda wo_text: True,
}


PROTOCOLS: dict[str, dict[str, Any]] = {
    "manifest_only": {
        "applies_when": "context_window_in_wo",
        "description": (
            "When the work-order has a smart_grep context_window block, "
            "constrain the LLM to emit ONLY a ## Manifest section. "
            "apply_manifest materializes the named helpers verbatim."
        ),
        "format_block": (
            "## Manifest\n"
            "copy: <helper_name> → <relative/dest/path.py>\n"
            "copy: <helper_name> → <relative/dest/path.py>\n"
            "copy: <helper_name> → <relative/other/path.py>"
        ),
        "rules": (
            "RULES for ## Manifest (this is the ONLY allowed output for "
            "this task — do not emit ## Create or ## Replace):\n"
            "- Each `copy:` line names a helper from the context_window "
            "block (the JSON `name` field of each `### ...` subheading).\n"
            "- The destination is a relative path inside the staging dir, "
            "drawn from the work-order's files_in list.\n"
            "- Manifest order is preserved per destination — list helpers "
            "in the order you want them to appear in the output file.\n"
            "- You MAY include one or more ## Create directives ONLY for "
            "files that contain no helpers from the context_window "
            "(typically empty __init__.py marker files). Every other "
            "file_in MUST be filled via Manifest, not Replace.\n"
            "- The Blocker escape valve still applies if the spec is "
            "ambiguous or contradictory."
        ),
        # Catcher rules: regex constraints on the audit-tape text.
        "must_contain_re": r"^##\s+Manifest\b",
        "must_not_contain_re": r"^##\s+Replace\s*:",
        # At least one valid copy: line must be present.
        "min_copy_lines": 1,
        "copy_line_re": (
            r"^\s*copy\s*:\s*(?P<name>\S[^→\n]*?)\s*(?:→|->)\s*"
            r"(?P<dest>\S[^\n]*?)\s*$"
        ),
    },
    "redirect_only": {
        # The "Contract" half of an Expand-Contract / Move refactor:
        # delete top-level definitions from the source file and add the
        # imports that replace them. Sibling of manifest_only — the LLM
        # emits a ## Redirect block; apply_redirect rewrites the file
        # AST-aware (delete named def/class, prepend import block).
        #
        # Use this AFTER manifest_only has produced the new module.
        # Together they make a Move refactor safe: phase 1 expands the
        # surface (extract), phase 2 contracts the origin (redirect).
        "applies_when": "context_window_in_wo",
        "description": (
            "Constrain the LLM to emit ONLY a ## Redirect section: per-"
            "name `delete:` and `add_import:` directives that move the "
            "definitions out of the source file and import them back in."
        ),
        "format_block": (
            "## Redirect\n"
            "delete: <name> from <relative/source/path.py>\n"
            "delete: <name> from <relative/source/path.py>\n"
            "add_import: from <module.path> import <name>, <name>"
        ),
        "rules": (
            "RULES for ## Redirect (this is the ONLY allowed output for "
            "this task — do not emit ## Manifest, ## Create, ## Replace):\n"
            "- Each `delete:` line names a top-level def/class/assign in "
            "the named source file. Only top-level names are removable; "
            "nested/inner names are out of scope.\n"
            "- Each `add_import:` line is a literal Python import "
            "statement (no placeholders) that brings the deleted names "
            "back into the source file's namespace from the new module.\n"
            "- Net effect: the source file's public surface is unchanged; "
            "the names now live elsewhere and are imported in.\n"
            "- The Blocker escape valve still applies if the spec is "
            "ambiguous or contradictory."
        ),
        # Catcher rules: regex constraints on the audit-tape text.
        "must_contain_re": r"^##\s+Redirect\b",
        "must_not_contain_re": r"^##\s+(?:Manifest|Replace|Create)\b",
        # At least one directive line must be present. The validator's
        # min_copy_lines/copy_line_re keys are reused (label-agnostic):
        # one combined regex matches BOTH delete: and add_import: lines.
        "min_copy_lines": 1,
        "copy_line_re": (
            r"^\s*(?:delete\s*:\s*\S[^\n]*"
            r"|add_import\s*:\s*(?:from\s+\S+\s+)?import\s+\S[^\n]*)$"
        ),
    },
    "celery_task_only": {
        # Single Celery worker module under command_center/workers/.
        # Accepts EITHER a ## Create (full file, new or replacement) OR a
        # ## Patch with one or more ### replace_function: blocks for
        # surgical AST-driven edits to an existing file. Patch shape lets
        # follow-up slices fill in handler bodies without re-emitting the
        # entire file every time.
        "applies_when": "always",
        "description": (
            "Constrain the LLM to emit either ONE ## Create directive (full "
            "Celery worker module under command_center/workers/) OR ONE "
            "## Patch directive with ### replace_function: blocks that "
            "splice new bodies into existing top-level functions in a "
            "command_center/workers/ file."
        ),
        "format_block": (
            "Option A (new file or full rewrite):\n"
            "## Create: command_center/workers/<feature>.py\n"
            "```python\n"
            "\"\"\"<one short sentence>\"\"\"\n"
            "from __future__ import annotations\n"
            "\n"
            "import logging\n"
            "from celery import shared_task\n"
            "from sqlalchemy import text as sa_text\n"
            "\n"
            "from tgd.core.database import ControlSessionLocal\n"
            "\n"
            "logger = logging.getLogger(__name__)\n"
            "\n"
            "@shared_task\n"
            "def <verb>_<noun>() -> dict[str, int]:\n"
            "    ...\n"
            "```\n"
            "\n"
            "Option B (surgical AST patch of existing file — preferred when "
            "only one or two functions change):\n"
            "## Patch: command_center/workers/<existing>.py\n"
            "### replace_function: <existing_top_level_function_name>\n"
            "```python\n"
            "def <existing_top_level_function_name>(<args>) -> <ret>:\n"
            "    \"\"\"new body docstring\"\"\"\n"
            "    # new body\n"
            "```\n"
            "(More `### replace_function:` blocks may follow; each replaces "
            "one top-level def.)"
        ),
        "rules": (
            "RULES for celery_task_only:\n"
            "- Emit either ONE ## Create directive OR ONE ## Patch "
            "directive — never both, never multiple of either.\n"
            "- The rel_path MUST start with command_center/workers/ "
            "and end .py.\n"
            "- For ## Create: STRICT TOP-OF-FILE ORDER (docstring, "
            "`from __future__`, blank, imports). Tasks decorated with "
            "@shared_task; type-annotated; idempotent. DB session via "
            "`ControlSessionLocal()` inside try/finally.\n"
            "- For ## Patch: each `### replace_function: <name>` block "
            "replaces one TOP-LEVEL def in the named file. The block "
            "body is the FULL new def (including `def <name>(...)` "
            "signature, decorators if any, and indented body). The "
            "function name in the header MUST match the def in the "
            "block. Nested defs are out of scope.\n"
            "- Lines <= 120 chars; B904 on except blocks (re-raise via "
            "`raise ... from exc`).\n"
            "- Any trailing Verification Manifest MUST be `#`-prefixed "
            "comment lines inside the .py file (or omitted). NEVER emit a "
            "raw `## Manifest` / `## Delta` Markdown block after the closing "
            "code fence — ruff parses it as invalid Python syntax.\n"
            "- The Blocker escape valve still applies."
        ),
        "must_contain_re": (
            r"(?ms)^##\s+(?:Create|Patch)\s*:\s*command_center/workers/"
        ),
        "must_not_contain_re": r"^##\s+(?:Replace|Manifest|Redirect)\b",
        "min_copy_lines": 0,
        "copy_line_re": r".*",
    },
    "pytest_only": {
        # One or more pytest test files under tgd/tests/cc/.
        # Filenames must start with test_; functions must start with test_.
        "applies_when": "always",
        "description": (
            "Constrain the LLM to emit one or more ## Create directives "
            "for pytest test modules under tgd/tests/cc/. Each must "
            "include at least one `def test_<...>(...)` function."
        ),
        "format_block": (
            "## Create: tgd/tests/cc/test_<feature>.py\n"
            "```python\n"
            "\"\"\"<one short sentence>\"\"\"\n"
            "from __future__ import annotations\n"
            "\n"
            "import pytest\n"
            "from sqlalchemy.orm import Session\n"
            "\n"
            "def test_<descriptive>() -> None:\n"
            "    ...\n"
            "```"
        ),
        "rules": (
            "RULES for pytest_only:\n"
            "- Every ## Create rel_path MUST start with tgd/tests/cc/ "
            "and the filename MUST start with `test_` and end .py.\n"
            "- Every test function name MUST start with `test_`.\n"
            "- STRICT TOP-OF-FILE ORDER: docstring, then `from __future__ "
            "import annotations`, then imports.\n"
            "- NEVER mock the database. Use real Postgres fixtures.\n"
            "- NEVER hardcode tenant/staff UUIDs — route through a "
            "fixture helper.\n"
            "- Lines <= 120 chars; B904 on except blocks.\n"
            "- Any trailing Verification Manifest MUST be `#`-prefixed "
            "comment lines inside the .py file (or omitted). NEVER emit a "
            "raw `## Manifest` / `## Delta` Markdown block after the closing "
            "code fence — ruff parses it as invalid Python syntax.\n"
            "- The Blocker escape valve still applies."
        ),
        "must_contain_re": (
            r"(?ms)^##\s+Create\s*:\s*tgd/tests/cc/test_.*?"
            r"def\s+test_"
        ),
        "must_not_contain_re": r"^##\s+(?:Replace|Patch|Manifest|Redirect)\b",
        "min_copy_lines": 0,
        "copy_line_re": r".*",
    },
    "fastapi_router_only": {
        # Single FastAPI router under command_center/backend/routers/.
        # Must use APIRouter(prefix="/api/cc/...", tags=[...]) and gate
        # every non-public route via require_capability or comment
        # # public: above the decorator.
        "applies_when": "always",
        "description": (
            "Constrain the LLM to emit ONE ## Create directive: a single "
            "FastAPI router file with APIRouter(prefix=, tags=), Pydantic "
            "v2 request/response models, and require_capability gating "
            "on every non-public route."
        ),
        "format_block": (
            "## Create: command_center/backend/routers/<surface>.py\n"
            "```python\n"
            "\"\"\"<one short sentence>\"\"\"\n"
            "from __future__ import annotations\n"
            "\n"
            "from fastapi import APIRouter, Depends, HTTPException, status\n"
            "from pydantic import BaseModel\n"
            "from sqlalchemy.orm import Session\n"
            "from sqlalchemy import text as sa_text\n"
            "\n"
            "from command_center.backend.auth import StaffPrincipal\n"
            "from command_center.backend.capabilities import "
            "require_capability\n"
            "from tgd.core.database import get_control_db\n"
            "\n"
            "router = APIRouter(prefix=\"/api/cc/<surface>\", "
            "tags=[\"cc-<surface>\"])\n"
            "\n"
            "# … endpoints with @router.<method> + Depends gates\n"
            "```"
        ),
        "rules": (
            "RULES for fastapi_router_only:\n"
            "- Emit exactly ONE ## Create directive. No ## Replace, "
            "## Patch, ## Manifest, ## Redirect.\n"
            "- The rel_path MUST start with command_center/backend/"
            "routers/ and end .py.\n"
            "- STRICT TOP-OF-FILE ORDER: docstring (line 1), `from "
            "__future__ import annotations` (line 2), blank line, then "
            "imports.\n"
            "- The router MUST be assigned to a module-level name "
            "`router = APIRouter(prefix=\"/api/cc/<surface>\", tags=[...])`.\n"
            "- Every non-public route MUST gate via Depends("
            "require_capability(\"<cap>\")). Public routes need a "
            "`# public:` comment immediately above the decorator.\n"
            "- For red-tier capabilities, also add Depends("
            "require_step_up).\n"
            "- Pydantic v2 only. NEVER `class Config:` — use "
            "`model_config = ConfigDict(...)`.\n"
            "- Lines <= 120 chars.\n"
            "- Within `except Exception as exc:`, re-raise via "
            "`raise ... from exc` (ruff B904).\n"
            "- Any trailing Verification Manifest MUST be `#`-prefixed "
            "comment lines inside the .py file (or omitted). NEVER emit a "
            "raw `## Manifest` / `## Delta` Markdown block after the closing "
            "code fence — ruff parses it as invalid Python syntax.\n"
            "- The Blocker escape valve still applies."
        ),
        "must_contain_re": (
            r"(?ms)^##\s+Create\s*:\s*command_center/backend/routers/"
            r".*?from\s+__future__\s+import\s+annotations.*?"
            r"router\s*=\s*APIRouter\("
        ),
        "must_not_contain_re": r"^##\s+(?:Replace|Patch|Manifest|Redirect)\b",
        "min_copy_lines": 0,
        "copy_line_re": r".*",
    },
    "python_module_only": {
        # Python module under command_center/backend/. One or more
        # ## Create directives, each producing a runnable .py file with
        # `from __future__ import annotations` + type annotations.
        "applies_when": "always",
        "description": (
            "Constrain the LLM to emit one or more ## Create directives "
            "for Python modules under command_center/backend/. Each file "
            "MUST start with `from __future__ import annotations`."
        ),
        "format_block": (
            "## Create: command_center/backend/<module>.py\n"
            "```python\n"
            "\"\"\"<one short sentence module summary>\"\"\"\n"
            "from __future__ import annotations\n"
            "\n"
            "from collections.abc import Callable\n"
            "from typing import Any\n"
            "# ... rest of imports, then code\n"
            "```"
        ),
        "rules": (
            "RULES for python_module_only (this is the ONLY allowed output):\n"
            "- Every ## Create rel_path MUST start with command_center/"
            "backend/ and end .py.\n"
            "- STRICT TOP-OF-FILE ORDER (ruff E402 trap): Line 1 = "
            "docstring, Line 2 = `from __future__ import annotations`, "
            "Line 3 = blank, Lines 4+ = all other imports. NEVER place "
            "`from __future__ import annotations` BEFORE the docstring "
            "or with a blank line between them — that puts the docstring "
            "BETWEEN two import groups and ruff flags it E402.\n"
            "- Every public function and method MUST have type annotations "
            "on parameters and return.\n"
            "- Never use `**kwargs` on __init__ when subclassing a "
            "framework class — leaks runtime-only keys (the alembic "
            "specialist hit this; same trap here).\n"
            "- Inside `except Exception as exc:` blocks, re-raise via "
            "`raise SomeError(...) from exc` (ruff B904).\n"
            "- Lines MUST be 120 characters or fewer.\n"
            "- The Blocker escape valve still applies if the spec is "
            "ambiguous or contradictory."
        ),
        "must_contain_re": (
            r"(?ms)^##\s+Create\s*:\s*command_center/backend/.*?"
            r"from\s+__future__\s+import\s+annotations"
        ),
        "must_not_contain_re": r"^##\s+(?:Replace|Patch|Manifest|Redirect)\b",
        "min_copy_lines": 0,
        "copy_line_re": r".*",
    },
    "alembic_only": {
        # Single-file alembic revision. Implementer emits ONE ## Create
        # whose rel_path matches tgd/migrations/versions/<rev>_<slug>.py
        # and whose body contains a runnable revision: revision/down_revision,
        # def upgrade(), def downgrade(), op.* calls only (no raw connection
        # work, no schema introspection at import time). The catcher rejects
        # output that lacks any of those four anchors.
        "applies_when": "always",
        "description": (
            "Constrain the LLM to emit ONE ## Create directive: a single "
            "alembic revision file with revision/down_revision IDs, "
            "upgrade/downgrade functions, and op.* DDL only."
        ),
        "format_block": (
            "## Create: <relative/path/to/migration.py>\n"
            "```python\n"
            "\"\"\"<commit subject>\"\"\"\n"
            "from alembic import op\n"
            "import sqlalchemy as sa\n"
            "\n"
            "revision = \"<12-hex>\"\n"
            "down_revision = \"<prior-rev-or-None>\"\n"
            "branch_labels = None\n"
            "depends_on = None\n"
            "\n"
            "def upgrade() -> None:\n"
            "    op.create_table(...)\n"
            "\n"
            "def downgrade() -> None:\n"
            "    op.drop_table(...)\n"
            "```"
        ),
        "rules": (
            "RULES for alembic_only (this is the ONLY allowed output):\n"
            "- Emit exactly ONE ## Create directive. No ## Replace, ## "
            "Patch, ## Manifest, ## Redirect.\n"
            "- The rel_path MUST be under tgd/migrations/versions/ and end "
            ".py.\n"
            "- The file MUST define module-level `revision = \"<hex>\"` and "
            "`down_revision = ...` (string or None).\n"
            "- The file MUST define `def upgrade() -> None:` and "
            "`def downgrade() -> None:`. downgrade MUST reverse upgrade — "
            "every CREATE has a matching DROP, every ALTER an inverse.\n"
            "- Use `op.create_table`, `op.add_column`, `op.create_index`, "
            "`op.execute(...)`. Do NOT open SQLAlchemy connections, do NOT "
            "introspect schema at import time, do NOT import application "
            "models.\n"
            "- For UUID PKs use `sa.dialects.postgresql.UUID(as_uuid=True)` "
            "with `server_default=sa.text(\"gen_random_uuid()\")`.\n"
            "- Postgres-only is fine; SQLite portability is NOT required.\n"
            "- The Blocker escape valve still applies if the spec is "
            "ambiguous or contradictory."
        ),
        "must_contain_re": (
            r"(?ms)^##\s+Create\s*:.*?revision\s*=.*?down_revision\s*="
            r".*?def\s+upgrade\s*\(.*?def\s+downgrade\s*\("
        ),
        "must_not_contain_re": r"^##\s+(?:Replace|Patch|Manifest|Redirect)\b",
        "min_copy_lines": 0,
        "copy_line_re": r".*",
    },
}


def get(protocol_id: str) -> dict[str, Any] | None:
    return PROTOCOLS.get(protocol_id)


def applies(protocol_id: str, wo_text: str) -> bool:
    """True if the protocol's applies_when condition holds for this WO."""
    proto = PROTOCOLS.get(protocol_id)
    if proto is None:
        return False
    cond_name = proto.get("applies_when", "always")
    cond = CONDITIONS.get(cond_name, CONDITIONS["always"])
    return bool(cond(wo_text))
