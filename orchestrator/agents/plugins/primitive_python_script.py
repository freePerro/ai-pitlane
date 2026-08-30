"""PythonScriptPrimitive — the blank node. Drop it in and write Python.

Every other node in the registry is tied to a purpose: a scanner wraps a
specific tool, an implementer drives a specific agent. There was nothing
you could drag onto the canvas and just *write code in*, which makes the
graph editor a chooser rather than a builder — n8n has a Code node,
ComfyUI has custom nodes, and this had no equivalent.

**Runs as a subprocess, never in-process.** A snippet that raises, loops
forever or calls ``sys.exit`` would otherwise take the whole run down with
it, and the runtime is walking a DAG on behalf of other nodes. A
subprocess gives a real timeout and a blast radius of one node.

The contract is deliberately small:

* ``inputs`` — a dict of upstream node id -> that node's output, JSON-safe,
  already in scope when your snippet starts.
* ``config`` — this node's own config, also in scope.
* Assign ``result`` to whatever you want downstream nodes to see. A dict
  is the useful shape, because ``output_schema`` keys and ``${token}``
  substitution both read dict keys.

Nothing is auto-imported beyond the standard library, and no orchestrator
internals are reachable — the snippet runs in its own interpreter with
only what it imports itself.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from typing import Any

from orchestrator.agents import register

logger = logging.getLogger(__name__)

_DEFAULT_CODE = '''# `inputs` and `config` are already in scope.
# Assign `result` to whatever downstream nodes should see.

result = {"ok": True, "message": "hello from python_script"}
'''

# The snippet runs inside this. Keeping the harness here rather than in the
# snippet means a user's code never has to know about the JSON protocol.
_HARNESS = '''
import json, sys, traceback

payload = json.loads(sys.stdin.read() or "{}")
inputs = payload.get("inputs", {})
config = payload.get("config", {})
result = None

try:
    exec(compile(payload["code"], "<python_script node>", "exec"), globals())
except Exception:
    print(json.dumps({
        "ok": False,
        "error": traceback.format_exc(limit=6).strip().splitlines()[-1],
        "traceback": traceback.format_exc(limit=6),
    }))
    sys.exit(0)

try:
    json.dumps(result)
except (TypeError, ValueError):
    result = repr(result)

print(json.dumps({"ok": True, "result": result}))
'''


def _json_safe(value: Any) -> Any:
    """Best-effort conversion so upstream outputs can cross the pipe.

    Upstream nodes return dataclasses and custom objects. Rather than
    refusing to run, anything unserialisable is handed over as its repr —
    a snippet can still read it, and the alternative is a node that fails
    for reasons the author cannot see.
    """
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        pass
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    for attr in ("to_dict", "_asdict"):
        method = getattr(value, attr, None)
        if callable(method):
            try:
                return _json_safe(method())
            except Exception:  # noqa: BLE001
                break
    data = getattr(value, "__dict__", None)
    if isinstance(data, dict) and data:
        return {str(k): _json_safe(v) for k, v in data.items()}
    return repr(value)


@register("primitive", "python_script")
class PythonScriptPrimitive:
    """Run a Python snippet as a graph node."""

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "format": "textarea",
                    "default": _DEFAULT_CODE,
                    "description": (
                        "Python to run. `inputs` (upstream node id -> its "
                        "output) and `config` are in scope; assign `result` "
                        "to what downstream nodes should see."
                    ),
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 60,
                    "description": "Kill the snippet after this many seconds.",
                },
                "python_path": {
                    "type": "string",
                    "description": (
                        "Interpreter to run the snippet with. Defaults to the "
                        "one running the orchestrator."
                    ),
                },
            },
            "additionalProperties": False,
        }

    @classmethod
    def output_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {
                "ok": {
                    "type": "boolean",
                    "description": "False when the snippet raised or timed out.",
                },
                "result": {
                    "type": "object",
                    "description": "Whatever the snippet assigned to `result`.",
                },
                "error": {"type": "string", "description": "The exception line."},
            },
        }

    def run(
        self,
        inputs: dict[str, Any],
        execution_context: Any,
        config: dict,
    ) -> dict[str, Any]:
        code = config.get("code", _DEFAULT_CODE)
        if not isinstance(code, str) or not code.strip():
            return {"ok": False, "error": "python_script node has no code"}
        timeout_s = int(config.get("timeout_s", 60) or 60)
        interpreter = str(config.get("python_path") or sys.executable)

        payload = json.dumps({
            "code": code,
            "config": {k: _json_safe(v) for k, v in (config or {}).items() if k != "code"},
            "inputs": {
                str(node_id): _json_safe(getattr(out, "output", out))
                for node_id, out in (inputs or {}).items()
            },
        })

        try:
            proc = subprocess.run(
                [interpreter, "-c", _HARNESS],
                input=payload, capture_output=True, text=True,
                timeout=timeout_s, check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": f"snippet exceeded timeout_s={timeout_s}",
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        stdout = (proc.stdout or "").strip()
        if not stdout:
            tail = (proc.stderr or "").strip()[-300:]
            return {
                "ok": False,
                "error": f"snippet produced no output (rc={proc.returncode})",
                "stderr_tail": tail,
            }

        try:
            # The harness prints one JSON object as its last line; a snippet
            # that also printed is not an error, so only the last line counts.
            decoded = json.loads(stdout.splitlines()[-1])
        except (TypeError, ValueError):
            return {
                "ok": False,
                "error": "snippet output was not JSON",
                "stdout_tail": stdout[-300:],
            }

        if not decoded.get("ok"):
            logger.warning(
                "python_script node failed: %s", decoded.get("error", "")
            )
            return decoded

        result = decoded.get("result")
        # A dict result is merged up so downstream ${tokens} and
        # output_schema keys can see it directly, which is the whole point
        # of declaring outputs.
        if isinstance(result, dict):
            return {"ok": True, "result": result, **result}
        return {"ok": True, "result": result}
