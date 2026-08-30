"""Single side-effect import site for every built-in plugin.

Both the dashboard (graph_dashboard.py) and the watchdog
(watchdog/__main__.py) need every plugin registered in ``_REGISTRY``
before they can load a ProjectGraph. Historically each process had
its own import list, which drifted — a plugin added to the dashboard
but not the watchdog would silently 500 on launch with
``registered: []``.

Importing THIS module pulls every built-in plugin in once. Processes
that need the full registry do ``from orchestrator.agents
import _builtin_registry  # noqa: F401`` at startup.

When adding a new plugin, extend this file's import list and that's
the only place.
"""
# pragma: the imports below are pure side-effect; F401 is intentional.
from __future__ import annotations

# Role-level plugin modules (agents/)
from orchestrator.agents import implementer_claude_cli  # noqa: F401
from orchestrator.agents import reviewer_local_ai  # noqa: F401
from orchestrator.agents import router_rule_based  # noqa: F401
from orchestrator.agents import scanner_adversarial  # noqa: F401
from orchestrator.agents import supervisor_deterministic_python  # noqa: F401

# Plugin-pack modules (agents/plugins/).  Import every non-private module so
# dashboard-created plugins become registered after a restart without needing
# a second hand edit in this file.
import importlib
import pkgutil

from orchestrator.agents import plugins as _plugins_pkg

for _mod in pkgutil.iter_modules(_plugins_pkg.__path__):
    if not _mod.name.startswith("_"):
        importlib.import_module(f"{_plugins_pkg.__name__}.{_mod.name}")
