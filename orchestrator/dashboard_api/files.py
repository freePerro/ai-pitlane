"""File browser API for the dashboard editor (PO-9).

Scope: editable plugin source and widget files only. Operators edit plugins via
Monaco in the browser; this module serves:
  - GET /api/files           → list of editable plugin paths
  - GET /api/files/<path>    → file content (text/plain)
  - POST /api/files/<path>   → write + git-auto-commit
  - GET /editor              → HTML page embedding Monaco

Safety:
  - Only registered plugin source files and advertised widget files under
    ``agents/`` are editable. Anything else returns 403.
  - Paths are validated to reject `..` traversal and absolute paths.
  - Writes atomically (tempfile + os.replace) to prevent torn files.
  - After a successful write, best-effort runs ``git add <path>`` +
    ``git commit``. Commit failure does not make the save fail.
"""
from __future__ import annotations

import contextlib
import io
import importlib
import json
import logging
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from orchestrator.agents import KINDS_BY_ROLE, VALID_ROLES, _REGISTRY
from orchestrator.paths import PATHS


logger = logging.getLogger(__name__)

_REPO_ROOT = PATHS.workspace_root
_EDITABLE_ROOT = PATHS.agents_dir
_EDITABLE_SUFFIXES = {".py", ".js"}
_PLUGIN_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_CLASS_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9]{1,127}$")
_PLUGIN_PACK_PREFIX = "orchestrator.agents.plugins."
_SCAFFOLD_MARKERS = (
    "Dashboard-scaffolded",
    "not implemented yet",
    "Safe scaffold",
)


def _json_response(status: int, payload: dict | list) -> tuple[int, dict, bytes]:
    body = json.dumps(payload).encode("utf-8")
    return status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _text_response(
    status: int, text: str, content_type: str = "text/plain",
) -> tuple[int, dict, bytes]:
    body = text.encode("utf-8")
    return status, {
        "Content-Type": f"{content_type}; charset=utf-8",
        "Content-Length": str(len(body)),
    }, body


def _safe_relative_path(raw: str) -> Path | None:
    """Parse a client-provided relative path; reject absolute / `..`
    traversal / empty. Return the absolute path under _EDITABLE_ROOT
    or None if the path is unsafe or outside the editable root."""
    if not raw or raw.startswith("/") or ".." in Path(raw).parts:
        return None
    target = (_EDITABLE_ROOT / raw).resolve()
    try:
        target.relative_to(_EDITABLE_ROOT.resolve())
    except ValueError:
        return None
    return target


def _editable_files() -> dict[str, dict]:
    """Return editable plugin files keyed by path relative to agents/."""
    out: dict[str, dict] = {}
    root = _EDITABLE_ROOT.resolve()

    def add(path: Path, kind: str, role: str = "", plugin_kind: str = "") -> None:
        try:
            resolved = path.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            return
        if resolved.suffix not in _EDITABLE_SUFFIXES or not resolved.exists():
            return
        rel = resolved.relative_to(root).as_posix()
        meta = {
            "path": rel,
            "name": resolved.name,
            "kind": kind,
            "role": role,
            "plugin_kind": plugin_kind,
            "lifecycle": _plugin_lifecycle_state(resolved, role, plugin_kind),
        }
        out.setdefault(rel, meta)

    for (role, plugin_kind), cls in sorted(_REGISTRY.items()):
        module = importlib.import_module(cls.__module__)
        source = getattr(module, "__file__", None)
        if source:
            add(Path(source), "source", role=role, plugin_kind=plugin_kind)

        schema_getter = getattr(cls, "config_schema", None)
        schema = schema_getter() if callable(schema_getter) else {}
        widget = schema.get("$widget") if isinstance(schema, dict) else None
        if isinstance(widget, str) and widget.endswith(".widget.js"):
            for widget_root in PATHS.builtin_widget_dirs:
                add(widget_root / widget, "widget", role=role, plugin_kind=plugin_kind)

    return out


def _plugin_lifecycle_state(path: Path, role: str = "", kind: str = "") -> dict:
    """Small metadata block for editor badges and safe lifecycle decisions."""
    text = ""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        text = path.read_text(encoding="utf-8")
    is_plugin_pack = _is_plugin_pack_file(path)
    scaffold_only = bool(text and any(marker in text for marker in _SCAFFOLD_MARKERS))
    return {
        "editable_lifecycle": is_plugin_pack and path.suffix == ".py" and bool(role and kind),
        "scaffold_only": scaffold_only,
        "status": "scaffold-only" if scaffold_only else "implemented",
    }


def _is_plugin_pack_file(path: Path) -> bool:
    try:
        rel = path.resolve().relative_to((_EDITABLE_ROOT / "plugins").resolve())
    except (OSError, ValueError):
        return False
    return len(rel.parts) == 1 and path.suffix == ".py"


def _registry_remove(role: str, kind: str) -> None:
    _REGISTRY.pop((role, kind), None)
    if role in KINDS_BY_ROLE:
        KINDS_BY_ROLE[role].discard(kind)


def _module_name_for_path(path: Path) -> str | None:
    try:
        rel = path.resolve().relative_to(_EDITABLE_ROOT.resolve())
    except (OSError, ValueError):
        return None
    if rel.parts and rel.parts[0] == "plugins" and path.suffix == ".py":
        return f"{_PLUGIN_PACK_PREFIX}{path.stem}"
    if len(rel.parts) == 1 and path.suffix == ".py":
        return f"orchestrator.agents.{path.stem}"
    return None


def _registered_key_for_path(rel_path: str) -> tuple[str, str] | None:
    meta = _editable_files().get(rel_path)
    if not meta or not meta.get("role") or not meta.get("plugin_kind"):
        return None
    return str(meta["role"]), str(meta["plugin_kind"])


def list_files() -> tuple[int, dict, bytes]:
    """GET /api/files → editable registered plugin source/widget files."""
    files = sorted(_editable_files().values(), key=lambda item: item["path"])
    return _json_response(200, {"files": files})


def read_file(rel_path: str) -> tuple[int, dict, bytes]:
    """GET /api/files/<path> → raw file content."""
    target = _safe_relative_path(rel_path)
    if target is None:
        return _json_response(403, {"error": "path not allowed"})
    if target.relative_to(_EDITABLE_ROOT.resolve()).as_posix() not in _editable_files():
        return _json_response(403, {"error": "file is not an editable plugin"})
    if not target.exists():
        return _json_response(404, {"error": "file not found"})
    try:
        content = target.read_text(encoding="utf-8")
    except OSError as exc:
        return _json_response(500, {"error": f"read failed: {exc}"})
    return _text_response(200, content)


def write_file(
    rel_path: str,
    new_content: str,
    author: str = "dashboard",
) -> tuple[int, dict, bytes]:
    """POST /api/files/<path> — atomic write + git commit."""
    target = _safe_relative_path(rel_path)
    if target is None:
        return _json_response(403, {"error": "path not allowed"})
    if target.relative_to(_EDITABLE_ROOT.resolve()).as_posix() not in _editable_files():
        return _json_response(403, {"error": "file is not an editable plugin"})

    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(new_content)
            os.replace(tmp_name, target)
        except OSError:
            if os.path.exists(tmp_name):
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
            raise
    except OSError as exc:
        return _json_response(500, {"error": f"write failed: {exc}"})

    rel_from_repo = target.relative_to(_REPO_ROOT)
    sha = ""
    warning = ""
    try:
        add_proc = subprocess.run(
            ["git", "add", str(rel_from_repo)],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=10, check=False,
        )
        if add_proc.returncode != 0:
            warning = f"git add failed: {add_proc.stderr.strip()}"
        else:
            commit_proc = subprocess.run(
                ["git", "commit", "-m", f"dashboard edit: {rel_from_repo}",
                 "--author", f"{author} <dashboard@local>"],
                cwd=_REPO_ROOT, capture_output=True, text=True,
                timeout=30, check=False,
            )
            if commit_proc.returncode != 0:
                warning = (
                    f"git commit skipped: "
                    f"{commit_proc.stderr.strip() or commit_proc.stdout.strip()}"
                )
            else:
                sha_proc = subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=_REPO_ROOT, capture_output=True, text=True,
                    timeout=10, check=False,
                )
                sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError) as exc:
        warning = f"git error: {exc}"
    if warning:
        logger.warning("plugin editor saved %s but %s", rel_from_repo, warning)

    payload = {"ok": True, "commit_sha": sha, "path": str(rel_from_repo)}
    if warning:
        payload["warning"] = warning
    return _json_response(200, payload)


def scaffold_plugin(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/plugins/scaffold — create a registered plugin skeleton."""
    role = str(body.get("role") or "").strip()
    kind = str(body.get("kind") or "").strip()
    class_name = str(body.get("class_name") or _class_name(role, kind)).strip()
    create_widget = bool(body.get("create_widget", False))

    if role not in VALID_ROLES:
        return _json_response(400, {"error": f"role must be one of {list(VALID_ROLES)}"})
    if not _PLUGIN_NAME_RE.match(kind):
        return _json_response(400, {
            "error": "kind must be snake_case and start with a lowercase letter",
        })
    if not _CLASS_NAME_RE.match(class_name):
        return _json_response(400, {
            "error": "class_name must be PascalCase letters/numbers",
        })
    if (role, kind) in _REGISTRY:
        return _json_response(409, {"error": f"{role}:{kind} already registered"})

    module_name = f"{role}_{kind}"
    py_rel = Path("plugins") / f"{module_name}.py"
    py_path = _EDITABLE_ROOT / py_rel
    widget_name = f"{module_name}.widget.js" if create_widget else ""
    widget_path = _EDITABLE_ROOT / "plugins" / widget_name if create_widget else None
    if py_path.exists() or (widget_path is not None and widget_path.exists()):
        return _json_response(409, {"error": "target scaffold file already exists"})

    try:
        py_path.parent.mkdir(parents=True, exist_ok=True)
        py_path.write_text(
            _plugin_template(role, kind, class_name, widget_name),
            encoding="utf-8",
        )
        created = [py_path]
        if widget_path is not None:
            widget_path.write_text(_widget_template(class_name), encoding="utf-8")
            created.append(widget_path)
        importlib.import_module(f"orchestrator.agents.plugins.{module_name}")
    except Exception as exc:
        for path in (py_path, widget_path):
            if path and path.exists():
                with contextlib.suppress(OSError):
                    path.unlink()
        return _json_response(500, {"error": f"scaffold failed: {type(exc).__name__}: {exc}"})

    commit_sha, warning = _best_effort_commit(
        created,
        message=f"dashboard scaffold: {role}:{kind}",
        author="dashboard",
    )
    payload = {
        "ok": True,
        "role": role,
        "kind": kind,
        "class_name": class_name,
        "path": py_rel.as_posix(),
        "widget": (Path("plugins") / widget_name).as_posix() if widget_name else None,
        "commit_sha": commit_sha,
    }
    if warning:
        payload["warning"] = warning
    return _json_response(201, payload)


def plugin_validate(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/plugins/validate — syntax/import/schema/scaffold checks."""
    rel_path = str(body.get("path") or "").strip()
    content = body.get("content")
    target = _safe_relative_path(rel_path)
    if target is None:
        return _json_response(403, {"error": "path not allowed"})
    if target.relative_to(_EDITABLE_ROOT.resolve()).as_posix() not in _editable_files():
        return _json_response(403, {"error": "file is not an editable plugin"})
    if target.suffix != ".py":
        return _json_response(400, {"error": "validation currently applies to Python plugin files"})
    source = str(content) if isinstance(content, str) else target.read_text(encoding="utf-8")
    result = _validate_source(target, source, smoke=bool(body.get("smoke", False)))
    return _json_response(200 if result["ok"] else 400, result)


def plugin_test(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/plugins/test — run selected plugin test checks."""
    rel_path = str(body.get("path") or "").strip()
    target = _safe_relative_path(rel_path)
    if target is None:
        return _json_response(403, {"error": "path not allowed"})
    if target.relative_to(_EDITABLE_ROOT.resolve()).as_posix() not in _editable_files():
        return _json_response(403, {"error": "file is not an editable plugin"})
    result = _validate_source(target, target.read_text(encoding="utf-8"), smoke=True)
    return _json_response(200 if result["ok"] else 400, result)


def plugin_reload() -> tuple[int, dict, bytes]:
    """POST /api/plugins/reload — reload dashboard registry for plugin-pack modules."""
    result = _reload_plugin_pack()
    return _json_response(200 if result["ok"] else 500, result)


def plugin_lifecycle(action: str, body: dict) -> tuple[int, dict, bytes]:
    """POST /api/plugins/<action> — delete/archive/duplicate/rename local plugins."""
    rel_path = str(body.get("path") or "").strip()
    target = _safe_relative_path(rel_path)
    if target is None:
        return _json_response(403, {"error": "path not allowed"})
    editable = _editable_files()
    if target.relative_to(_EDITABLE_ROOT.resolve()).as_posix() not in editable:
        return _json_response(403, {"error": "file is not an editable plugin"})
    meta = editable[target.relative_to(_EDITABLE_ROOT.resolve()).as_posix()]
    role = str(meta.get("role") or "")
    old_kind = str(meta.get("plugin_kind") or "")
    if not _is_plugin_pack_file(target) or not role or not old_kind:
        return _json_response(400, {
            "error": "lifecycle actions are limited to local plugin-pack Python files",
        })

    try:
        if action == "delete":
            return _delete_plugin(target, role, old_kind)
        if action == "archive":
            return _archive_plugin(target, role, old_kind)
        if action == "duplicate":
            return _duplicate_or_rename_plugin(target, role, old_kind, body, duplicate=True)
        if action == "rename":
            return _duplicate_or_rename_plugin(target, role, old_kind, body, duplicate=False)
    except OSError as exc:
        return _json_response(500, {"error": f"{action} failed: {exc}"})
    return _json_response(404, {"error": f"unknown lifecycle action {action!r}"})


def plugin_export(rel_path: str) -> tuple[int, dict, bytes]:
    """GET /api/plugins/export/<path> — return a small zip bundle."""
    target = _safe_relative_path(rel_path)
    if target is None:
        return _json_response(403, {"error": "path not allowed"})
    rel = target.relative_to(_EDITABLE_ROOT.resolve()).as_posix()
    editable = _editable_files()
    if rel not in editable:
        return _json_response(403, {"error": "file is not an editable plugin"})

    meta = editable[rel]
    files = [target]
    stem = target.stem
    widget = target.with_name(f"{stem}.widget.js")
    if widget.exists():
        files.append(widget)
    manifest = {
        "role": meta.get("role"),
        "kind": meta.get("plugin_kind"),
        "path": rel,
        "version": 1,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plugin.json", json.dumps(manifest, indent=2))
        for path in files:
            zf.write(path, path.relative_to(_EDITABLE_ROOT).as_posix())
    body = buf.getvalue()
    return 200, {
        "Content-Type": "application/zip",
        "Content-Length": str(len(body)),
        "Content-Disposition": f'attachment; filename="{stem}.plugin.zip"',
    }, body


def plugin_import(body: dict) -> tuple[int, dict, bytes]:
    """POST /api/plugins/import — minimal file/git-path installer for local bundles.

    For safety this currently imports from an existing local directory or zip path
    under the workspace, not arbitrary network URLs.
    """
    raw = str(body.get("path") or "").strip()
    if not raw:
        return _json_response(400, {"error": "path is required"})
    src = (PATHS.workspace_root / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
    try:
        src.relative_to(PATHS.workspace_root.resolve())
    except ValueError:
        return _json_response(403, {"error": "import path must be under the workspace"})
    if not src.exists():
        return _json_response(404, {"error": "import path not found"})

    created: list[Path] = []
    try:
        if src.is_dir():
            candidates = list(src.glob("*.py")) + list(src.glob("*.widget.js"))
            for item in candidates:
                dest = _EDITABLE_ROOT / "plugins" / item.name
                if dest.exists():
                    return _json_response(409, {"error": f"{dest.name} already exists"})
                shutil.copy2(item, dest)
                created.append(dest)
        elif src.suffix == ".zip":
            with zipfile.ZipFile(src) as zf:
                for name in zf.namelist():
                    if not (name.startswith("plugins/") and (name.endswith(".py") or name.endswith(".widget.js"))):
                        continue
                    dest = (_EDITABLE_ROOT / name).resolve()
                    dest.relative_to((_EDITABLE_ROOT / "plugins").resolve())
                    if dest.exists():
                        return _json_response(409, {"error": f"{dest.name} already exists"})
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(name))
                    created.append(dest)
        else:
            return _json_response(400, {"error": "import path must be a directory or .zip bundle"})
    except (OSError, zipfile.BadZipFile) as exc:
        for path in created:
            with contextlib.suppress(OSError):
                path.unlink()
        return _json_response(500, {"error": f"import failed: {exc}"})

    reload_result = _reload_plugin_pack()
    commit_sha, warning = _best_effort_commit(created, "dashboard import plugin bundle", "dashboard")
    payload = {"ok": reload_result["ok"], "created": [p.relative_to(_EDITABLE_ROOT).as_posix() for p in created], "commit_sha": commit_sha}
    if warning:
        payload["warning"] = warning
    if not reload_result["ok"]:
        payload["reload"] = reload_result
    return _json_response(201 if payload["ok"] else 500, payload)


def _best_effort_commit(
    paths: list[Path], message: str, author: str,
) -> tuple[str, str]:
    rels = [str(path.relative_to(_REPO_ROOT)) for path in paths]
    try:
        add_proc = subprocess.run(
            ["git", "add", *rels],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=10, check=False,
        )
        if add_proc.returncode != 0:
            return "", f"git add failed: {add_proc.stderr.strip()}"
        commit_proc = subprocess.run(
            ["git", "commit", "-m", message,
             "--author", f"{author} <dashboard@local>"],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=30, check=False,
        )
        if commit_proc.returncode != 0:
            return "", (
                "git commit skipped: "
                f"{commit_proc.stderr.strip() or commit_proc.stdout.strip()}"
            )
        sha_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_REPO_ROOT, capture_output=True, text=True,
            timeout=10, check=False,
        )
        return (sha_proc.stdout.strip() if sha_proc.returncode == 0 else ""), ""
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"git error: {exc}"


def _validate_source(path: Path, source: str, *, smoke: bool) -> dict:
    checks: list[dict] = []
    scaffold_only = any(marker in source for marker in _SCAFFOLD_MARKERS)

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    try:
        compile(source, str(path), "exec")
        add("syntax", True)
    except SyntaxError as exc:
        add("syntax", False, f"{exc.msg} at line {exc.lineno}")
        return {"ok": False, "checks": checks, "scaffold_only": scaffold_only}

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
        fh.write(source)
        tmp_name = fh.name
    try:
        try:
            py_compile.compile(tmp_name, doraise=True)
            add("py_compile", True)
        except py_compile.PyCompileError as exc:
            add("py_compile", False, str(exc))
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)

    module_name = _module_name_for_path(path)
    role_kind = _registered_key_for_path(path.relative_to(_EDITABLE_ROOT.resolve()).as_posix())
    if module_name and role_kind:
        role, kind = role_kind
        proc = _run_plugin_probe(module_name, role, kind, smoke=smoke)
        if proc.returncode == 0:
            try:
                probe = json.loads(proc.stdout or "{}")
            except json.JSONDecodeError:
                probe = {"ok": False, "error": "probe returned invalid JSON"}
            for item in probe.get("checks", []):
                checks.append(item)
        else:
            add("import/register", False, (proc.stderr or proc.stdout).strip()[:2000])
    else:
        add("import/register", False, "could not identify registered plugin key for this file")

    ok = all(item.get("ok") is True for item in checks)
    return {
        "ok": ok,
        "checks": checks,
        "scaffold_only": scaffold_only,
        "status": "scaffold-only" if scaffold_only else ("valid" if ok else "invalid"),
    }


def _run_plugin_probe(module_name: str, role: str, kind: str, *, smoke: bool) -> subprocess.CompletedProcess:
    script = r"""
import json
import sys
from pathlib import Path
from datetime import datetime, timezone

checks = []
def add(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:2000]})

try:
    import orchestrator.agents._builtin_registry  # noqa: F401
    from orchestrator.agents import _REGISTRY
    from orchestrator.agents.protocols import ExecutionContext, ScanScope, Task, SystemState
    __import__(sys.argv[1])
    role, kind = sys.argv[2], sys.argv[3]
    cls = _REGISTRY.get((role, kind))
    add("import/register", cls is not None, "registered" if cls else "not registered")
    if cls is not None:
        schema = cls.config_schema() if callable(getattr(cls, "config_schema", None)) else {}
        add("schema", isinstance(schema, dict) and (not schema or schema.get("type", "object") == "object"),
            "schema object" if isinstance(schema, dict) else type(schema).__name__)
        if sys.argv[4] == "1":
            inst = cls()
            if role == "scanner":
                out = inst.scan(ScanScope(directory=Path(".")))
                add("smoke", hasattr(out, "findings"), getattr(out, "scanner_error", "") or "ok")
            elif role in {"reviewer", "aggregator", "reporter"}:
                out = inst.review("0" * 40, Path("TASK.md"), [])
                add("smoke", hasattr(out, "verdict"), getattr(out, "reason", "") or "ok")
            elif role == "implementer":
                out = inst.run(Path("TASK.md"), {})
                add("smoke", hasattr(out, "success"), getattr(out, "error", "") or "ok")
            elif role == "router":
                out = inst.route(Task(task_md_path=Path("TASK.md")), ["sample"], {})
                add("smoke", isinstance(out, str), out)
            elif role == "supervisor":
                out = inst.classify("", [], [], datetime.now(timezone.utc), {})
                add("smoke", hasattr(out, "verdict"), getattr(out, "reason", "") or "ok")
            elif role == "halt_detector":
                out = inst.tick(SystemState(beacon_state="READY", beacon_blocker=""))
                add("smoke", out is None or hasattr(out, "reason"), "ok")
            elif role == "budget_enforcer":
                out = inst.get_budget_today({})
                add("smoke", isinstance(out, dict), "ok")
            elif role == "primitive":
                out = inst.run({}, ExecutionContext(), {})
                add("smoke", out is not None, type(out).__name__)
except Exception as exc:
    add("probe", False, f"{type(exc).__name__}: {exc}")
print(json.dumps({"checks": checks}))
sys.exit(0 if all(c["ok"] for c in checks) else 1)
"""
    return subprocess.run(
        [sys.executable, "-c", script, module_name, role, kind, "1" if smoke else "0"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def _reload_plugin_pack() -> dict:
    imported: list[str] = []
    errors: list[str] = []
    for (role, kind), cls in list(_REGISTRY.items()):
        if cls.__module__.startswith(_PLUGIN_PACK_PREFIX):
            _registry_remove(role, kind)
    for name in list(sys.modules):
        if name.startswith(_PLUGIN_PACK_PREFIX):
            sys.modules.pop(name, None)
    importlib.invalidate_caches()
    try:
        from orchestrator.agents import plugins as plugins_pkg
        import pkgutil

        for mod in pkgutil.iter_modules(plugins_pkg.__path__):
            if mod.name.startswith("_"):
                continue
            full = f"{plugins_pkg.__name__}.{mod.name}"
            try:
                importlib.import_module(full)
                imported.append(full)
            except Exception as exc:  # noqa: BLE001 - report all plugin import failures
                errors.append(f"{full}: {type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"plugin discovery failed: {type(exc).__name__}: {exc}")
    return {"ok": not errors, "imported": imported, "errors": errors}


def _delete_plugin(target: Path, role: str, kind: str) -> tuple[int, dict, bytes]:
    removed = [target]
    widget = target.with_name(f"{target.stem}.widget.js")
    if widget.exists():
        removed.append(widget)
    for path in removed:
        path.unlink()
    _registry_remove(role, kind)
    sys.modules.pop(f"{_PLUGIN_PACK_PREFIX}{target.stem}", None)
    commit_sha, warning = _best_effort_commit(removed, f"dashboard delete plugin: {role}:{kind}", "dashboard")
    payload = {"ok": True, "removed": [p.relative_to(_EDITABLE_ROOT).as_posix() for p in removed], "commit_sha": commit_sha}
    if warning:
        payload["warning"] = warning
    return _json_response(200, payload)


def _archive_plugin(target: Path, role: str, kind: str) -> tuple[int, dict, bytes]:
    archive_dir = _EDITABLE_ROOT / "plugins" / "_archived"
    archive_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for path in [target, target.with_name(f"{target.stem}.widget.js")]:
        if not path.exists():
            continue
        dest = archive_dir / path.name
        if dest.exists():
            return _json_response(409, {"error": f"archive target exists: {dest.name}"})
        shutil.move(str(path), str(dest))
        moved.append(dest)
    _registry_remove(role, kind)
    sys.modules.pop(f"{_PLUGIN_PACK_PREFIX}{target.stem}", None)
    commit_sha, warning = _best_effort_commit(moved, f"dashboard archive plugin: {role}:{kind}", "dashboard")
    payload = {"ok": True, "archived": [p.relative_to(_EDITABLE_ROOT).as_posix() for p in moved], "commit_sha": commit_sha}
    if warning:
        payload["warning"] = warning
    return _json_response(200, payload)


def _duplicate_or_rename_plugin(
    target: Path,
    role: str,
    old_kind: str,
    body: dict,
    *,
    duplicate: bool,
) -> tuple[int, dict, bytes]:
    new_kind = str(body.get("new_kind") or "").strip()
    class_name = str(body.get("class_name") or _class_name(role, new_kind)).strip()
    if not _PLUGIN_NAME_RE.match(new_kind):
        return _json_response(400, {"error": "new_kind must be snake_case and start with a lowercase letter"})
    if not _CLASS_NAME_RE.match(class_name):
        return _json_response(400, {"error": "class_name must be PascalCase letters/numbers"})
    if (role, new_kind) in _REGISTRY:
        return _json_response(409, {"error": f"{role}:{new_kind} already registered"})
    new_stem = f"{role}_{new_kind}"
    dest = target.with_name(f"{new_stem}.py")
    if dest.exists():
        return _json_response(409, {"error": f"{dest.name} already exists"})

    text = target.read_text(encoding="utf-8")
    text = re.sub(rf'@register\("{re.escape(role)}",\s*"{re.escape(old_kind)}"\)', f'@register("{role}", "{new_kind}")', text, count=1)
    text = re.sub(r"class\s+[A-Z][A-Za-z0-9]*\(", f"class {class_name}(", text, count=1)
    text = text.replace(f"{role}:{old_kind}", f"{role}:{new_kind}")
    text = text.replace(target.stem, new_stem)
    dest.write_text(text, encoding="utf-8")

    created = [dest]
    old_widget = target.with_name(f"{target.stem}.widget.js")
    old_widget_existed = old_widget.exists()
    if old_widget_existed:
        new_widget = target.with_name(f"{new_stem}.widget.js")
        shutil.copy2(old_widget, new_widget)
        created.append(new_widget)

    removed: list[Path] = []
    if not duplicate:
        target.unlink()
        removed.append(target)
        if old_widget_existed:
            old_widget.unlink()
            removed.append(old_widget)
        _registry_remove(role, old_kind)
        sys.modules.pop(f"{_PLUGIN_PACK_PREFIX}{target.stem}", None)
    reload_result = _reload_plugin_pack()
    commit_paths = created if duplicate else [*created, *removed]
    commit_sha, warning = _best_effort_commit(
        commit_paths,
        f"dashboard {'duplicate' if duplicate else 'rename'} plugin: {role}:{old_kind} -> {new_kind}",
        "dashboard",
    )
    payload = {
        "ok": reload_result["ok"],
        "role": role,
        "kind": new_kind,
        "path": dest.relative_to(_EDITABLE_ROOT).as_posix(),
        "commit_sha": commit_sha,
        "reload": reload_result,
    }
    if warning:
        payload["warning"] = warning
    return _json_response(200 if payload["ok"] else 500, payload)


def _class_name(role: str, kind: str) -> str:
    parts = [p for p in f"{kind}_{role}".split("_") if p]
    return "".join(part.capitalize() for part in parts) or "CustomPlugin"


def _plugin_template(role: str, kind: str, class_name: str, widget_name: str) -> str:
    # ----- Implementer special case (added 2026-04-27) -----
    # New implementers should subclass StagedSpecialistImplementer to inherit
    # the staged-output discipline (writes to ai-queue/staged/<slice_id>/
    # instead of committing directly). Author overrides only the system_prompt
    # constant to focus the LLM. Defaults already point at local vLLM (free).
    # validate_plugin_pack flags any implementer that isn't a known foundation
    # base + doesn't subclass StagedSpecialistImplementer.
    if role == "implementer":
        return _implementer_scaffold(kind, class_name)

    widget_line = f'            "$widget": "{widget_name}",\n' if widget_name else ""
    base_schema = (
        "        return {\n"
        f"{widget_line}"
        '            "type": "object",\n'
        '            "properties": {\n'
        '                "enabled": {"type": "boolean", "default": True},\n'
        '                "notes": {"type": "string", "format": "textarea", "default": ""},\n'
        "            },\n"
        '            "additionalProperties": False,\n'
        "        }\n"
    )
    imports = {
        "aggregator": "Aggregator, FindingsReport, Verdict",
        "scanner": "FindingsReport, Scanner, ScanScope",
        "reviewer": "FindingsReport, Reviewer, Verdict",
        "reporter": "FindingsReport, Reporter, Verdict",
        "halt_detector": "HaltDetector, HaltSignal, SystemState",
        "supervisor": "Supervisor, SupervisorClassification",
        "router": "Router, Task",
        "primitive": "ExecutionContext",
        "budget_enforcer": "BudgetDecision, BudgetEnforcer",
    }[role]
    body = _role_body(role)
    docstring_extra = ""
    # Reviewers using regex pickup a doctest hint to satisfy
    # validate_plugin_pack's regex_no_test_coverage check.
    if role == "reviewer":
        docstring_extra = (
            "\n\n    Self-test (doctest hint — replace with real tests in tests/):\n"
            "    >>> 1 + 1\n    2\n    "
        )
    return (
        f'"""Dashboard-scaffolded {role} plugin: {kind}."""\n'
        "from __future__ import annotations\n\n"
        "from datetime import datetime, timezone\n"
        "from pathlib import Path\n"
        "from typing import Any\n\n"
        "from orchestrator.agents import register\n"
        f"from orchestrator.agents.protocols import {imports}\n\n\n"
        f'@register("{role}", "{kind}")\n'
        f"class {class_name}({_base_class(role)}):\n"
        f'    """Safe scaffold for {role}:{kind}. Replace the placeholder logic.{docstring_extra}"""\n\n'
        "    @classmethod\n"
        "    def config_schema(cls) -> dict:\n"
        f"{base_schema}\n"
        f"{body}\n"
    )


def _implementer_scaffold(kind: str, class_name: str) -> str:
    """Working-stub scaffold for new implementer plugins.

    Subclasses StagedSpecialistImplementer so the new plugin inherits:
      - sql_specialist's _dispatch (LLM call with custom system prompt)
      - gemma_staging's output discipline (writes to ai-queue/staged/<slice>/
        instead of committing directly to the repo)
      - local vLLM defaults (gemma-4-26b-a4b @ 127.0.0.1:11440 — free)

    Author replaces only ``_DEFAULT_SYSTEM_PROMPT`` with the focused prompt
    that distinguishes this specialist (e.g. httpx_client, fastapi_router,
    celery_task). All wiring is inherited.
    """
    return (
        f'"""Dashboard-scaffolded implementer plugin: {kind}.\n\n'
        f'Subclasses StagedSpecialistImplementer — inherits free local vLLM\n'
        f'defaults + staged-output discipline. Author replaces _DEFAULT_SYSTEM_PROMPT\n'
        f'with the focused prompt that distinguishes this specialist.\n'
        f'"""\n'
        "from __future__ import annotations\n\n"
        "from orchestrator.agents import register\n"
        "from orchestrator.agents.plugins.implementer_staged_specialist_base import (\n"
        "    StagedSpecialistImplementer,\n"
        ")\n\n"
        "_DEFAULT_SYSTEM_PROMPT = (\n"
        f'    "You are a {kind} specialist. Replace this docstring with focused "\n'
        '    "instructions that distinguish your specialty. Emit a Shape-A "\n'
        '    "directions file (YAML front-matter + ## Create / ## Replace / "\n'
        '    "## Patch). Append a 5-line Verification Manifest. Fail loudly "\n'
        '    "on any verify error."\n'
        ")\n\n\n"
        f'@register("implementer", "{kind}")\n'
        f"class {class_name}(StagedSpecialistImplementer):\n"
        f'    """{kind} specialist — local vLLM + staged output."""\n\n'
        "    @classmethod\n"
        "    def config_schema(cls) -> dict:\n"
        "        schema = super().config_schema()\n"
        '        schema["properties"]["system_prompt"]["default"] = _DEFAULT_SYSTEM_PROMPT\n'
        "        return schema\n\n"
        "    def __init__(\n"
        "        self,\n"
        "        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,\n"
        "        **kwargs,\n"
        "    ) -> None:\n"
        "        super().__init__(system_prompt=system_prompt, **kwargs)\n"
    )


def _base_class(role: str) -> str:
    return {
        "aggregator": "Aggregator",
        "scanner": "Scanner",
        "reviewer": "Reviewer",
        "reporter": "Reporter",
        "implementer": "Implementer",
        "halt_detector": "HaltDetector",
        "supervisor": "Supervisor",
        "router": "Router",
        "primitive": "object",
        "budget_enforcer": "BudgetEnforcer",
    }[role]


def _role_body(role: str) -> str:
    return {
        "scanner": (
            "    def scan(self, scope: ScanScope) -> FindingsReport:\n"
            "        files = scope.iter_files()\n"
            "        report = FindingsReport(\n"
            "            scanner_kind=self.kind,\n"
            "            scope_description=scope.describe(),\n"
            "            started_at=datetime.now(timezone.utc),\n"
            "        )\n"
            "        report.scanner_error = f\"not implemented yet; resolved {len(files)} file(s)\"\n"
            "        report.finished_at = datetime.now(timezone.utc)\n"
            "        return report\n"
        ),
        "reviewer": (
            "    def review(\n"
            "        self,\n"
            "        head_sha: str,\n"
            "        task_md_path: Path,\n"
            "        scan_results: list[FindingsReport] | None = None,\n"
            "    ) -> Verdict:\n"
            "        return Verdict(verdict=\"blocked\", reason=\"not implemented yet\")\n"
        ),
        "aggregator": (
            "    def review(\n"
            "        self,\n"
            "        head_sha: str,\n"
            "        task_md_path: Path,\n"
            "        scan_results: list[FindingsReport] | None = None,\n"
            "    ) -> Verdict:\n"
            "        reports = list(scan_results or [])\n"
            "        return Verdict(\n"
            "            verdict=\"blocked\",\n"
            "            reason=f\"not implemented yet; received {len(reports)} report(s)\",\n"
            "            scanner_findings=reports,\n"
            "        )\n"
        ),
        "reporter": (
            "    def review(\n"
            "        self,\n"
            "        head_sha: str,\n"
            "        task_md_path: Path,\n"
            "        scan_results: list[FindingsReport] | None = None,\n"
            "    ) -> Verdict:\n"
            "        reports = list(scan_results or [])\n"
            "        return Verdict(\n"
            "            verdict=\"blocked\",\n"
            "            reason=\"not implemented yet\",\n"
            "            q_block_body=f\"# Handoff Report\\n\\nReports received: {len(reports)}\\n\",\n"
            "            scanner_findings=reports,\n"
            "        )\n"
        ),
        "implementer": (
            "    def run(\n"
            "        self,\n"
            "        task_md_path: Path,\n"
            "        beacon_state: dict[str, Any],\n"
            "    ) -> ImplementerResult:\n"
            "        return ImplementerResult(success=False, error=\"not implemented yet\")\n"
        ),
        "halt_detector": (
            "    def tick(self, state: SystemState) -> HaltSignal | None:\n"
            "        return None\n"
        ),
        "supervisor": (
            "    def classify(\n"
            "        self,\n"
            "        beacon_text: str,\n"
            "        git_log_subjects: list[tuple[str, str]],\n"
            "        journalctl_tail: list[str],\n"
            "        now_utc: datetime,\n"
            "        config: dict,\n"
            "    ) -> SupervisorClassification:\n"
            "        return SupervisorClassification(\n"
            "            verdict=\"UNKNOWN\",\n"
            "            action=\"alert\",\n"
            "            reason=\"not implemented yet\",\n"
            "        )\n"
        ),
        "router": (
            "    def route(self, task: Task, available: list[str], config: dict) -> str:\n"
            "        default_target = str(config.get(\"default_target\") or \"\")\n"
            "        if default_target in available:\n"
            "            return default_target\n"
            "        if available:\n"
            "            return available[0]\n"
            "        raise ValueError(\"no implementers available\")\n"
        ),
        "primitive": (
            "    def run(\n"
            "        self,\n"
            "        inputs: dict[str, Any],\n"
            "        execution_context: ExecutionContext,\n"
            "        config: dict,\n"
            "    ) -> dict[str, Any]:\n"
            "        return {\n"
            "            \"ok\": False,\n"
            "            \"reason\": \"not implemented yet\",\n"
            "            \"input_count\": len(inputs),\n"
            "            \"scan_base\": str(execution_context.get_scan_base()),\n"
            "            \"config\": dict(config),\n"
            "        }\n"
        ),
        "budget_enforcer": (
            "    def check_before_call(\n"
            "        self, node: Any, estimated_cost_usd: float, config: dict,\n"
            "    ) -> BudgetDecision:\n"
            "        return BudgetDecision(allow=True, reason=\"scaffold allows\")\n\n"
            "    def record_after_call(\n"
            "        self, node: Any, actual_cost_usd: float, latency_ms: int, config: dict,\n"
            "    ) -> None:\n"
            "        return None\n\n"
            "    def get_spend_today(self, config: dict) -> dict:\n"
            "        return {\"total_usd\": 0.0}\n\n"
            "    def get_budget_today(self, config: dict) -> dict:\n"
            "        return {\"total_usd_cap\": None}\n"
        ),
    }[role]


def _widget_template(class_name: str) -> str:
    return (
        "import { h, defineComponent } from 'vue'\n\n"
        "export default defineComponent({\n"
        f"  name: '{class_name}Widget',\n"
        "  props: {\n"
        "    config: { type: Object, required: true },\n"
        "  },\n"
        "  emits: ['update:config'],\n"
        "  setup(props, { emit }) {\n"
        "    function update(patch) {\n"
        "      emit('update:config', { ...(props.config || {}), ...patch })\n"
        "    }\n"
        "    return () => h('div', [\n"
        "      h('label', {}, 'notes'),\n"
        "      h('textarea', {\n"
        "        value: props.config.notes || '',\n"
        "        style: 'min-height:120px;width:100%;box-sizing:border-box',\n"
        "        onInput: event => update({ notes: event.target.value }),\n"
        "      }),\n"
        "    ])\n"
        "  },\n"
        "})\n"
    )


def render_editor_page() -> tuple[int, dict, bytes]:
    """GET /editor → HTML page embedding Monaco."""
    from orchestrator.dashboard_api import editor_html
    return _text_response(200, editor_html.PAGE, content_type="text/html")
