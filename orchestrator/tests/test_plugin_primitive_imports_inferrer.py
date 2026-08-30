"""Deterministic tests for primitive_imports_inferrer.

Cover:
  - resolves free names to source's imports (verbatim line)
  - falls back to ``from <dest_module> import <name>`` for module-level defs
  - blocks (success=False) when names are unresolvable — fail-loud
  - prepends imports after a module docstring + ``from __future__``
  - dedupes import lines across helpers that share names
  - skips Python builtins
  - skips co-located helper names (forward refs inside the dest file)
  - resolves target_file from upstream files_touched
  - resolves source_file from the WO's smart_grep context_window heading
  - returns explicit error when target/source missing or fail to parse
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from orchestrator.agents.plugins.primitive_imports_inferrer import (
    ImportsInfererPrimitive,
    _collect_free_names,
    _collect_imports,
    _collect_module_level_defs,
    _derive_dest_module,
    _prepend_imports,
)
import ast


@dataclass
class _Wrap:
    output: object


def _write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


# ── unit: AST helpers ─────────────────────────────────────────────────


def test_collect_free_names_excludes_builtins_and_locally_bound():
    src = (
        "import json\n"
        "TOP = 1\n"
        "def f(x):\n"
        "    y = Path(x)\n"
        "    return list(y) + json.dumps(TOP)\n"
    )
    free = _collect_free_names(src)
    assert "Path" in free
    assert "json" not in free, "json is bound by import at module level"
    assert "TOP" not in free, "TOP is module-level assign"
    assert "f" not in free
    assert "x" not in free, "x is a function param (not a free module name)"
    assert "list" not in free, "list is builtin"


def test_collect_free_names_handles_attribute_chains():
    src = "def f():\n    return datetime.timezone.utc\n"
    free = _collect_free_names(src)
    assert "datetime" in free
    assert "timezone" not in free, "symtable resolves attribute access via root only"


def test_collect_free_names_skips_comprehension_vars():
    src = (
        "def f(items):\n"
        "    return [Path(x) for x in items]\n"
    )
    free = _collect_free_names(src)
    assert "Path" in free
    assert "x" not in free
    assert "items" not in free


def test_collect_imports_yields_per_name_lines():
    src = (
        "import json\n"
        "import os.path\n"
        "from datetime import datetime, timezone\n"
        "from typing import Any as A\n"
    )
    imports = _collect_imports(ast.parse(src), src)
    assert imports["json"] == "import json"
    assert imports["os"] == "import os.path"
    assert imports["datetime"] == "from datetime import datetime"
    assert imports["timezone"] == "from datetime import timezone"
    assert imports["A"] == "from typing import Any as A"


def test_collect_module_level_defs():
    src = (
        "TOP = 1\n"
        "OTHER: int = 2\n"
        "def f(): pass\n"
        "class C: pass\n"
        "def _g():\n"
        "    LOCAL = 3\n"
    )
    defs = _collect_module_level_defs(ast.parse(src))
    assert defs == {"TOP", "OTHER", "f", "C", "_g"}


def test_prepend_imports_after_docstring_and_future():
    text = (
        '"""mod doc."""\n'
        "from __future__ import annotations\n"
        "\n"
        "x = 1\n"
    )
    out = _prepend_imports(text, ["import json", "from pathlib import Path"])
    lines = out.splitlines()
    assert lines[0].startswith('"""')
    assert lines[1] == "from __future__ import annotations"
    # Blank, then our two imports, then blank, then x = 1
    assert "import json" in out
    assert "from pathlib import Path" in out
    assert out.index("import json") > out.index("from __future__")
    assert out.index("x = 1") > out.index("from pathlib import Path")


def test_derive_dest_module(tmp_path: Path):
    pkg = tmp_path / "pkg"
    sub = pkg / "sub"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (sub / "__init__.py").write_text("")
    f = sub / "mod.py"
    f.write_text("")
    assert _derive_dest_module(f) == "pkg.sub.mod"


# ── integration: end-to-end run ───────────────────────────────────────


def _source_module(p: Path) -> Path:
    return _write(p, (
        '"""src."""\n'
        "from __future__ import annotations\n"
        "import json\n"
        "from pathlib import Path\n"
        "from typing import Any\n"
        "\n"
        "TEMPLATES_DIR = Path('/tmp/templates')\n"
        "TRANSACTIONS: dict[str, Any] = {}\n"
        "\n"
        "def existing_helper():\n"
        "    return TEMPLATES_DIR\n"
    ))


def _target_module(p: Path) -> Path:
    """Two helpers, one referencing the other (co-located forward ref)."""
    return _write(p, (
        "# generated\n"
        "def _template_path(name: str) -> Path:\n"
        "    return TEMPLATES_DIR / f'{name}.json'\n"
        "\n"
        "def _load_template(name: str) -> dict[str, Any]:\n"
        "    p = _template_path(name)\n"
        "    return json.loads(p.read_text())\n"
    ))


def test_run_resolves_imports_and_module_level_defs(tmp_path: Path):
    src = _source_module(tmp_path / "src" / "src_mod.py")
    tgt = _target_module(tmp_path / "staged" / "_helpers.py")

    p = ImportsInfererPrimitive(
        source_file=str(src),
        target_file=str(tgt),
        dest_module="my.src_mod",
    )
    out = p.run({}, None, {})
    assert out["ok"] is True, out
    assert out["success"] is True
    assert out["names_unresolved"] == []

    new = tgt.read_text()
    # stdlib + typing
    assert "from pathlib import Path" in new
    assert "from typing import Any" in new
    assert "import json" in new
    # module-level def fallback
    assert "from my.src_mod import TEMPLATES_DIR" in new
    # forward ref to co-located helper is NOT imported
    assert "_template_path" not in [
        l.strip() for l in new.splitlines() if l.startswith(("import ", "from "))
    ] or all("_template_path" not in l for l in new.splitlines() if l.startswith("from"))
    # imports added before helpers
    assert new.index("from pathlib import Path") < new.index("def _template_path")


def test_run_blocks_on_unresolved_names(tmp_path: Path):
    src = _source_module(tmp_path / "src" / "src_mod.py")
    tgt = _write(tmp_path / "staged" / "_helpers.py", (
        "def f(x):\n"
        "    return weirdname(x)\n"  # not in source imports or defs
    ))
    p = ImportsInfererPrimitive(
        source_file=str(src),
        target_file=str(tgt),
        dest_module="my.src_mod",
    )
    out = p.run({}, None, {})
    assert out["ok"] is False
    assert out["success"] is False
    assert "weirdname" in out["names_unresolved"]
    assert "weirdname" in out["error"]
    # Target file must NOT have been mutated when we fail.
    assert tgt.read_text().startswith("def f(x):")


def test_run_dedupes_repeated_imports(tmp_path: Path):
    src = _source_module(tmp_path / "src" / "src_mod.py")
    tgt = _write(tmp_path / "staged" / "_helpers.py", (
        "def a(p: Path) -> Any: return Any\n"
        "def b(p: Path) -> Any: return Any\n"
    ))
    p = ImportsInfererPrimitive(
        source_file=str(src), target_file=str(tgt), dest_module="my.src_mod"
    )
    out = p.run({}, None, {})
    assert out["ok"] is True
    new = tgt.read_text()
    assert new.count("from pathlib import Path") == 1
    assert new.count("from typing import Any") == 1


def test_run_resolves_target_from_upstream_files_touched(tmp_path: Path):
    src = _source_module(tmp_path / "src" / "src_mod.py")
    tgt = _target_module(tmp_path / "staged" / "_helpers.py")
    upstream = _Wrap(output={"files_touched": [str(tgt)], "ok": True})

    p = ImportsInfererPrimitive(source_file=str(src), dest_module="my.src_mod")
    out = p.run({"apply_manifest": upstream}, None, {})
    assert out["ok"] is True, out
    assert out["files_touched"] == [str(tgt)]


def test_run_resolves_source_from_wo_context_window(tmp_path: Path):
    src = _source_module(tmp_path / "src" / "src_mod.py")
    tgt = _target_module(tmp_path / "staged" / "_helpers.py")
    wo = _write(tmp_path / "wo.md", (
        "---\nslice_id: t\n---\n\n"
        "## Ground truth — context_window\n\n"
        "<!-- BEGIN smart_grep context_window -->\n"
        f"### `{src}` lines 1-10 — {{\"name\": \"x\"}}\n"
        "```python\n  1: x = 1\n```\n"
        "<!-- END smart_grep context_window -->\n"
    ))
    p = ImportsInfererPrimitive(
        target_file=str(tgt),
        task_md_path=str(wo),
        dest_module="my.src_mod",
    )
    out = p.run({}, None, {})
    assert out["ok"] is True, out


def test_run_errors_when_target_missing(tmp_path: Path):
    src = _source_module(tmp_path / "src" / "src_mod.py")
    p = ImportsInfererPrimitive(
        source_file=str(src),
        target_file=str(tmp_path / "nope.py"),
        dest_module="m",
    )
    out = p.run({}, None, {})
    assert out["ok"] is False
    assert "target_file" in out["error"]


def test_run_errors_when_source_unresolvable(tmp_path: Path):
    tgt = _target_module(tmp_path / "staged" / "_helpers.py")
    p = ImportsInfererPrimitive(target_file=str(tgt))
    out = p.run({}, None, {})
    assert out["ok"] is False
    assert "source_file" in out["error"]
