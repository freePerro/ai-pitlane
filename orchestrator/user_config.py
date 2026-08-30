"""Where this tool keeps its own machine-local configuration.

One definition, because three stores need it — secrets, connections and
repositories — and three copies of a path rule is how three of them end up
disagreeing.

**``AI_PITLANE_CONFIG_DIR`` is checked before ``XDG_CONFIG_HOME``, and that
ordering is the point.** ``gh`` keeps its GitHub credentials under
``$XDG_CONFIG_HOME/gh``, so anything that moves XDG to relocate *our* files
also blinds ``gh`` — discovered the hard way when an isolated test suddenly
reported a logged-in GitHub account as logged out. A dedicated variable lets
our config be moved without reaching into anybody else's.
"""
from __future__ import annotations

import os
from pathlib import Path


def config_dir() -> Path:
    """The directory holding this tool's own config. Not created here."""
    override = (os.environ.get("AI_PITLANE_CONFIG_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    base = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "ai-pitlane"
