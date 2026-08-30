"""Default Router plugin — first-match-wins rule table. Supports
file_glob, file_regex, tag, and 'any' match types. Registers under
kind 'rule_based'."""
from __future__ import annotations

import fnmatch
import re
from pathlib import PurePath

from orchestrator.agents import register
from orchestrator.agents.protocols import Router, Task


@register("router", "rule_based")
class RuleBasedRouter(Router):
    """First-match-wins rule-table router.

    config = {
      "rules": [
        {"match": {"type": "file_glob", "value": "**/*.c"}, "target": "c_specialist"},
        {"match": {"type": "tag",       "value": "language:c"}, "target": "c_specialist"},
        {"match": {"type": "any"}, "target": "default_impl"}
      ],
      "default_target": "claude_cli"   # fallback when no rule matches
    }
    """

    @classmethod
    def config_schema(cls) -> dict:
        # $widget opts into the custom rule-table widget shipped alongside
        # this plugin (router_rule_based.widget.js). Dashboards without
        # the widget file fall back to the auto-rendered form.
        return {
            "$widget": "router_rule_based.widget.js",
            "type": "object",
            "properties": {
                "rules": {
                    "type": "array",
                    "description": "First-match-wins rule table",
                    "items": {
                        "type": "object",
                        "properties": {
                            "match": {
                                "type": "object",
                                "properties": {
                                    "type": {
                                        "type": "string",
                                        "enum": ["file_glob", "file_regex", "tag", "any"],
                                    },
                                    "value": {"type": "string"},
                                },
                                "required": ["type"],
                            },
                            "target": {
                                "type": "string",
                                "description": "implementer kind",
                            },
                        },
                        "required": ["match", "target"],
                    },
                },
                "default_target": {
                    "type": "string",
                    "description": "implementer kind to use when no rule matches",
                },
            },
            "additionalProperties": False,
        }

    def route(self, task: Task, available: list[str], config: dict) -> str:
        """Iterate rules; return the first matching target. Fall
        through to default_target if no rule matches."""
        for rule in config.get("rules", []):
            if self._matches(rule["match"], task):
                target = rule["target"]
                if target not in available:
                    raise ValueError(
                        f"matched rule target {target!r} not in available "
                        f"implementer kinds {available!r}"
                    )
                return target

        default_target = config.get("default_target")
        if default_target and default_target in available:
            return default_target

        raise ValueError(
            f"no rule matched and default_target {default_target!r} "
            f"is unset or not in available {available!r}"
        )

    def _matches(self, match_spec: dict, task: Task) -> bool:
        """Check if ``task`` satisfies ``match_spec``. Raises ValueError
        on unknown match types — callers should treat this as a
        misconfiguration."""
        m_type = match_spec["type"]
        val = match_spec.get("value")

        if m_type == "any":
            return True
        if m_type == "tag":
            if not isinstance(val, str):
                return False
            return val in task.tags
        if m_type == "file_glob":
            if not isinstance(val, str):
                return False
            # Real-world glob semantics: **/*.c is expected to match
            # both foo.c (zero directories) AND a/b/foo.c (any depth).
            # PurePath.match requires at least one directory for **;
            # fnmatch doesn't understand ** at all. Handle all three
            # cases: raw glob, PurePath match, and the zero-directory
            # case via fnmatch on the **/-stripped tail.
            stripped = val[3:] if val.startswith("**/") else val
            for p in task.file_paths:
                if (
                    fnmatch.fnmatch(p, val)
                    or PurePath(p).match(val)
                    or fnmatch.fnmatch(p, stripped)
                ):
                    return True
            return False
        if m_type == "file_regex":
            if not isinstance(val, str):
                return False
            pattern = re.compile(val, re.IGNORECASE)
            return any(pattern.search(p) for p in task.file_paths)

        raise ValueError(f"unknown match type: {m_type!r}")
