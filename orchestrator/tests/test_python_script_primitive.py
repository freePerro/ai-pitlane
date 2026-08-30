"""The blank node: drop it in and write Python (ERG-1 follow-up).

Every other node in the registry is tied to a purpose — a scanner wraps a
tool, an implementer drives an agent — so there was nothing to drag onto
the canvas and just write code in. That made the editor a chooser rather
than a builder.

The property these tests exist to protect is isolation. The snippet runs
as a subprocess, so a node that raises, hangs, or calls ``sys.exit`` costs
one node rather than the whole run — the runtime is walking a DAG on
behalf of other nodes and cannot afford user code in its own interpreter.
"""
from __future__ import annotations

from typing import Any

from orchestrator.agents import _builtin_registry, _REGISTRY  # noqa: F401
from orchestrator.agents.plugins.primitive_python_script import (
    PythonScriptPrimitive,
)


class _Up:
    """Stand-in for a NodeOutput — only ``.output`` is read."""

    def __init__(self, output: Any) -> None:
        self.output = output


def _run(code: str, inputs: dict | None = None, **cfg: Any) -> dict:
    return PythonScriptPrimitive().run(inputs or {}, None, {"code": code, **cfg})


# ── the contract ────────────────────────────────────────────────────


def test_a_snippet_returns_what_it_assigns_to_result():
    out = _run("result = {'answer': 42}")
    assert out["ok"] is True
    assert out["result"] == {"answer": 42}


def test_a_dict_result_is_merged_up_for_downstream_tokens():
    """${answer} and output_schema keys both read top-level dict keys, so a
    dict result has to surface there, not only nested under `result`."""
    out = _run("result = {'answer': 42}")
    assert out["answer"] == 42


def test_a_non_dict_result_is_still_returned():
    out = _run("result = [1, 2, 3]")
    assert out["ok"] is True and out["result"] == [1, 2, 3]


def test_upstream_outputs_are_in_scope():
    out = _run(
        "result = {'seen': inputs['up']['slice_id'].upper()}",
        inputs={"up": _Up({"slice_id": "s1"})},
    )
    assert out["seen"] == "S1"


def test_the_nodes_own_config_is_in_scope():
    out = PythonScriptPrimitive().run(
        {}, None, {"code": "result = {'got': config['threshold']}", "threshold": 7}
    )
    assert out["got"] == 7


def test_the_code_key_is_not_handed_back_as_config():
    """Otherwise every snippet sees its own source in `config`, which is
    noise at best and a recursion trap at worst."""
    out = _run("result = {'keys': sorted(config)}")
    assert "code" not in out["result"]["keys"]


# ── isolation: one bad node costs one node ──────────────────────────


def test_a_raising_snippet_fails_the_node_not_the_run():
    out = _run("1 / 0")
    assert out["ok"] is False
    assert "ZeroDivisionError" in out["error"]
    assert "traceback" in out


def test_a_hanging_snippet_is_killed_at_the_timeout():
    out = _run("import time; time.sleep(30)", timeout_s=1)
    assert out["ok"] is False
    assert "timeout_s=1" in out["error"]


def test_a_snippet_that_exits_does_not_take_the_runtime_with_it():
    out = _run("import sys; sys.exit(1)")
    assert out["ok"] is False


def test_an_empty_snippet_is_reported_not_silently_skipped():
    out = PythonScriptPrimitive().run({}, None, {"code": "   "})
    assert out["ok"] is False and "no code" in out["error"]


def test_a_snippet_that_prints_does_not_corrupt_the_result():
    """People debug with print(). Only the harness's last line is parsed."""
    out = _run("print('debugging')\nprint('more')\nresult = {'fine': True}")
    assert out["ok"] is True and out["fine"] is True


# ── crossing the process boundary ───────────────────────────────────


def test_an_unserialisable_upstream_output_still_reaches_the_snippet():
    """Upstream nodes return dataclasses. Refusing to run would fail for a
    reason the snippet author cannot see or fix."""
    class Weird:
        def __init__(self):
            self.field = "value"

    out = _run(
        "result = {'kind': str(type(inputs['up']))}",
        inputs={"up": _Up(Weird())},
    )
    assert out["ok"] is True


def test_an_unserialisable_result_is_repr_ed_rather_than_lost():
    out = _run("result = object()")
    assert out["ok"] is True
    assert "object" in str(out["result"])


def test_the_node_declares_what_it_emits():
    props = PythonScriptPrimitive.output_schema()["properties"]
    assert {"ok", "result", "error"} <= set(props)


def test_it_is_registered_as_a_primitive():
    assert ("primitive", "python_script") in _REGISTRY
