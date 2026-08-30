"""Where API keys live: one file, outside the repo, mode 600.

Plugins name an environment variable (``api_key_env``) rather than holding a
key, which is the right shape — a graph is committed to git and a key must
never be. But it left a gap: the only way to set one was to export it before
starting the dashboard, and nothing anywhere told you whether you had.

This closes that without moving secrets anywhere they can leak:

* **Outside the repository**, under ``$XDG_CONFIG_HOME`` (or ``~/.config``),
  so no ``.gitignore`` rule stands between a key and a commit.
* **Mode 600, in a 700 directory**, set *before* any content is written — a
  file that is briefly world-readable is world-readable.
* **Values go in and are never handed back.** ``describe()`` reports that a
  variable is set and how long it is; nothing in this module returns a value
  to a caller, so nothing above it can leak one to a browser or a log.
* **Applied to ``os.environ`` when loaded**, so subprocesses — which is what
  every agent node is — inherit them exactly as if you had exported them.

The format is deliberately dull: ``NAME=value``, one per line, no quoting and
no interpolation. A value containing a newline is refused rather than
mangled, because the format is line-based and a forged line is a forged
credential.
"""
from __future__ import annotations

import logging
import os
import re
import stat
from pathlib import Path

from orchestrator import user_config

logger = logging.getLogger(__name__)

#: Environment variable names we will write. Deliberately strict: the file
#: format is line-based, so a name containing "=" or a newline could forge
#: an entry.
_VALID_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

_DIR_MODE = 0o700
_FILE_MODE = 0o600

_HEADER = (
    "# ai-pitlane secrets. Written by the Connections panel.\n"
    "# One NAME=value per line. Never commit this file.\n"
)


class SecretsError(ValueError):
    """A refusal the caller should show the user, not a crash."""


def secrets_path() -> Path:
    """The store's location. See ``user_config`` for how it is resolved."""
    return user_config.config_dir() / "secrets.env"


def _read_pairs(path: Path) -> dict[str, str]:
    """Parse the store. Unreadable or malformed lines are skipped, not fatal."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("secrets file %s unreadable: %s", path, exc)
        return {}
    pairs: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if _VALID_NAME.match(name):
            pairs[name] = value
    return pairs


def _write_pairs(path: Path, pairs: dict[str, str]) -> None:
    """Replace the store atomically, never widening its permissions.

    The temp file is opened with 600 *before* anything is written to it.
    Writing first and chmod-ing afterwards leaves a window in which the key
    is readable by every user on the machine.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, _DIR_MODE)
    except OSError as exc:  # a shared parent we do not own is not fatal
        logger.warning("could not tighten %s to 700: %s", path.parent, exc)

    tmp = path.with_name(path.name + ".tmp")
    body = "".join(f"{name}={value}\n" for name, value in sorted(pairs.items()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_HEADER)
            handle.write(body)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, _FILE_MODE)
    tmp.replace(path)


def load_into_environ(*, override: bool = False) -> list[str]:
    """Apply stored secrets to ``os.environ``. Returns the names applied.

    ``override`` is False by default: a variable already exported in the
    shell that started the process wins, because that is the more explicit
    statement of intent and the easier one to reason about when debugging.
    """
    applied: list[str] = []
    for name, value in _read_pairs(secrets_path()).items():
        if override or not os.environ.get(name):
            os.environ[name] = value
            applied.append(name)
    if applied:
        # Names only, never values. A log line is the classic place a key
        # ends up by accident.
        logger.info(
            "loaded %d secret(s) from %s: %s",
            len(applied), secrets_path(), ", ".join(sorted(applied)),
        )
    return applied


def set_secret(name: str, value: str) -> None:
    """Store one secret and apply it to this process immediately.

    Applying it now is what makes the panel worth having: the next node to
    run picks it up without the dashboard being restarted.
    """
    name = (name or "").strip()
    if not _VALID_NAME.match(name):
        raise SecretsError(
            f"{name!r} is not a valid environment variable name "
            f"(A-Z, 0-9 and _, starting with a letter)"
        )
    value = (value or "").strip()
    if not value:
        raise SecretsError("value is empty — use clear to remove one instead")
    if "\n" in value or "\r" in value:
        raise SecretsError("value contains a newline, which this format cannot hold")

    pairs = _read_pairs(secrets_path())
    pairs[name] = value
    _write_pairs(secrets_path(), pairs)
    os.environ[name] = value
    logger.info("stored secret %s (%d characters)", name, len(value))


def clear_secret(name: str) -> bool:
    """Forget one secret, in the store and in this process.

    Returns True if it was stored. Clearing something that was exported in
    the shell removes it from this process but cannot un-export it for the
    next start, which ``describe`` reports as ``from_environment``.
    """
    name = (name or "").strip()
    if not _VALID_NAME.match(name):
        raise SecretsError(f"{name!r} is not a valid environment variable name")
    pairs = _read_pairs(secrets_path())
    existed = pairs.pop(name, None) is not None
    if existed:
        _write_pairs(secrets_path(), pairs)
    os.environ.pop(name, None)
    logger.info("cleared secret %s (was stored: %s)", name, existed)
    return existed


def describe(name: str) -> dict:
    """What is knowable about a secret without revealing it.

    Length is included because "I pasted it and it is 8 characters long" is
    how a truncated paste is spotted. The value never leaves this module.
    """
    stored = _read_pairs(secrets_path())
    live = os.environ.get(name)
    return {
        "name": name,
        "set": bool(live),
        "length": len(live) if live else 0,
        "stored_here": name in stored,
        "from_environment": bool(live) and name not in stored,
    }


def store_status() -> dict:
    """State of the store itself, for the panel to show once."""
    path = secrets_path()
    try:
        info = path.stat()
    except OSError:
        return {
            "path": str(path), "exists": False, "count": 0,
            "mode": None, "secure": True,
        }
    mode = stat.S_IMODE(info.st_mode)
    return {
        "path": str(path),
        "exists": True,
        "count": len(_read_pairs(path)),
        "mode": oct(mode),
        # Readable by group or other is a finding, not a detail.
        "secure": not (mode & 0o077),
    }
