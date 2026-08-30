"""The shape of "this needs a human" — one place, so every reader agrees.

An implementer that stops for a decision ends its closing message with a
fenced block::

    ```decision
    {"questions": [{"id": "D1", "question": "…", "options": ["a", "b"],
                    "recommended": "a"}]}
    ```

That block is the *only* thing the graph treats as a question. Prose that
merely sounds like a question is a failure like any other — the halt
classifier matches substrings of prose, and on 2026-08-26 it was shown that
"the acceptance criteria do not **set** the rounding rule" classifies as
``missing_env``. A namespaced sentinel in a structured block is how the
question survives that.

Three renderings share this module so they cannot drift:

* ``render_needed_section`` — the ``## Decisions needed`` section written into
  the work-order, carrying the questions as an HTML comment with JSON so the
  dashboard reads them back exactly rather than re-parsing markdown.
* ``render_answers_section`` — the ``## Decisions`` section a human (or the
  dashboard on their behalf) writes. One line per id.
* ``parse_answers_section`` — how the next implementer pass reads them.

Nothing here touches the filesystem; callers own the file.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

#: The failure message prefix the gate emits and the halt classifier keys on.
#: Namespaced so no plain-prose failure can collide with it by accident.
NEEDS_DECISION_SENTINEL = "needs_decision:"

NEEDED_HEADING = "## Decisions needed"
ANSWERS_HEADING = "## Decisions"

_FENCE = re.compile(r"```decision\s*(\{.*?\})\s*```", re.DOTALL)
_COMMENT = re.compile(r"<!--\s*decisions-needed\s+(\{.*?\})\s*-->", re.DOTALL)
_ANSWER_LINE = re.compile(r"^\s*(?:[-*]\s*)?([Dd]\d+)\s*[:—-]\s*(.+?)\s*$")
_STATUS_LINE = re.compile(r"^(status:\s*)\S+\s*$", re.MULTILINE)

MAX_QUESTIONS = 8


@dataclass
class Question:
    id: str
    question: str
    options: list[str] = field(default_factory=list)
    recommended: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_decision_block(text: str) -> tuple[list[Question], str]:
    """``(questions, error)`` — one of them is empty.

    Never guesses: a fence that is not valid JSON, or JSON without a
    non-empty ``questions`` list of objects with a ``question`` string, is an
    error naming what was wrong, not an empty question list. Ids are assigned
    ``D1…`` when missing so the human always has something to answer to.
    """
    if not text:
        return [], "no decision block"
    match = _FENCE.search(text)
    if not match:
        return [], "no decision block"
    try:
        payload = json.loads(match.group(1))
    except ValueError as exc:
        return [], f"decision block is not valid JSON: {exc}"
    raw = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not raw:
        return [], "decision block has no questions list"
    if len(raw) > MAX_QUESTIONS:
        return [], f"decision block asks {len(raw)} questions; the cap is {MAX_QUESTIONS}"

    questions: list[Question] = []
    seen: set[str] = set()
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            return [], f"question {index} is not an object"
        prompt = str(item.get("question") or "").strip()
        if not prompt:
            return [], f"question {index} has no text"
        qid = str(item.get("id") or f"D{index}").strip().upper()
        if not re.fullmatch(r"D\d+", qid) or qid in seen:
            qid = f"D{index}"
        seen.add(qid)
        options_raw = item.get("options")
        options = [str(o).strip() for o in options_raw if str(o).strip()] \
            if isinstance(options_raw, list) else []
        questions.append(Question(
            id=qid,
            question=prompt,
            options=options,
            recommended=str(item.get("recommended") or "").strip(),
        ))
    return questions, ""


def render_needed_section(questions: list[Question], *, where_to_answer: str = "") -> str:
    """The section the gate writes. Human-readable, machine-recoverable."""
    lines = [NEEDED_HEADING, ""]
    lines.append(
        "The implementer stopped without committing because these are not "
        "settled by the acceptance criteria. Answer every one in "
        f"`{ANSWERS_HEADING}` (one line per id, e.g. `- D1: …`) and set "
        "`status: pending`"
        + (f" — or {where_to_answer}." if where_to_answer else ".")
    )
    lines.append("")
    for q in questions:
        lines.append(f"### {q.id} — {q.question}")
        for opt in q.options:
            mark = " ← the implementer would pick this" if opt == q.recommended else ""
            lines.append(f"- {opt}{mark}")
        if q.recommended and q.recommended not in q.options:
            lines.append(f"- implementer's pick: {q.recommended}")
        lines.append("")
    payload = json.dumps({"questions": [q.to_dict() for q in questions]},
                         ensure_ascii=False)
    lines.append(f"<!-- decisions-needed {payload} -->")
    return "\n".join(lines).rstrip() + "\n"


def parse_needed_section(text: str) -> list[Question]:
    """The questions the gate wrote, read back from the comment. Empty if none."""
    match = _COMMENT.search(text or "")
    if not match:
        return []
    try:
        payload = json.loads(match.group(1))
    except ValueError:
        return []
    out: list[Question] = []
    for item in payload.get("questions") or []:
        if isinstance(item, dict) and item.get("id") and item.get("question"):
            out.append(Question(
                id=str(item["id"]), question=str(item["question"]),
                options=[str(o) for o in item.get("options") or []],
                recommended=str(item.get("recommended") or ""),
            ))
    return out


def render_answers_section(answers: dict[str, str]) -> str:
    lines = [ANSWERS_HEADING, ""]
    lines.append("Binding. Where these conflict with the acceptance criteria, "
                 "these win.")
    lines.append("")
    for qid, answer in answers.items():
        lines.append(f"- {qid}: {' '.join(str(answer).split())}")
    return "\n".join(lines) + "\n"


def parse_answers_section(text: str) -> dict[str, str]:
    """``{"D1": "…"}`` from the ``## Decisions`` section; empty if none."""
    body = _section_body(text or "", ANSWERS_HEADING)
    answers: dict[str, str] = {}
    for line in body.splitlines():
        m = _ANSWER_LINE.match(line)
        if m:
            answers[m.group(1).upper()] = m.group(2)
    return answers


def upsert_section(text: str, section: str) -> str:
    """Replace the section whose heading opens ``section``, or append it.

    A section runs from its ``## `` heading to the next ``## `` heading or the
    end of the document. Appending goes before ``## Worker status updates``
    when that section exists, so the audit trail stays last.
    """
    heading = section.splitlines()[0].strip()
    start, end = _section_span(text, heading)
    block = section.rstrip() + "\n"
    if start is not None:
        return text[:start] + block + ("\n" if end < len(text) else "") + text[end:]
    log_start, _ = _section_span(text, "## Worker status updates")
    if log_start is not None:
        return text[:log_start].rstrip() + "\n\n" + block + "\n" + text[log_start:]
    return text.rstrip() + "\n\n" + block


def remove_section(text: str, heading: str) -> str:
    start, end = _section_span(text, heading)
    if start is None:
        return text
    return (text[:start].rstrip() + "\n\n" + text[end:].lstrip("\n")).rstrip() + "\n"


def flip_status(text: str, new_status: str) -> str:
    """Rewrite the frontmatter ``status:`` line. Raises if there is none."""
    if not _STATUS_LINE.search(text):
        raise ValueError("work-order has no status: line to flip")
    return _STATUS_LINE.sub(rf"\g<1>{new_status}", text, count=1)


def count_status_flips(text: str, status: str) -> int:
    """How many times the audit trail records a flip to ``status``."""
    return len(re.findall(rf"status -> {re.escape(status)}\b", text or ""))


# ── internals ───────────────────────────────────────────────────────

def _section_span(text: str, heading: str) -> tuple[int | None, int]:
    pattern = re.compile(rf"^{re.escape(heading)}\s*$", re.MULTILINE)
    m = pattern.search(text)
    if not m:
        return None, 0
    nxt = re.compile(r"^## ", re.MULTILINE).search(text, m.end())
    return m.start(), (nxt.start() if nxt else len(text))


def _section_body(text: str, heading: str) -> str:
    start, end = _section_span(text, heading)
    if start is None:
        return ""
    return text[start:end]
