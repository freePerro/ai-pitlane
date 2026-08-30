# Plan 0004 — what counts as done

**Status:** **E BUILT** 2026-08-26 · A + D chosen, not yet built.
E: `node_session.agent_message()` extracts the agent's own closing message
instead of tailing the JSON envelope; `implementer_claude_cli` uses it; the
runbook no longer tells users to read a field that is gone. Measured effect:
an import error and a rate limit go from `unknown` to `import_error` and
`transient` — and `transient` is the only retryable category, so those
halts were being labelled non-retryable purely because the classifier was
handed JSON. "Already satisfied" is still `unknown`; that needs A.
**Revised the same day**, after Doug pointed out *"thats what the adversial
agent does"*: the verdict vocabulary and the verification engine **already
exist in this repo**, on the Reviewer side. The options below stand; what
changed is that A and D are now *extensions of existing machinery* rather
than new inventions. See "The asymmetry" below — it is the real defect.
**Date:** 2026-08-26
**Driver:** Doug — *"isn't this just the prompts being incorrect?"*, on a live
run that reported `failed` for work that was already complete.
**Extends** `plans/0003`. Supersedes nothing.

---

## The thing Doug was right about

I called this a reporting defect. It is not. It is a **contract mismatch
between the prompt and the check**, and the prompt half is ours too.

The testbed graph's `impl` node ends its prompt with:

> *"If the work-order cannot be completed as written, do not work around it:
> **make no commit**, and say plainly what stopped you."*

`implementer_claude_cli.py` then does this:

```python
pre_sha = _git_head_sha(repo)
...
f"no new commits after dispatch (rc={proc.returncode}); "
```

**The prompt sanctions "no commit" as a correct outcome. The code treats it
as failure.** In today's run Claude obeyed the prompt exactly — found the
work already committed at `1044630`, made no commit, explained itself — and
was marked failed for it. That cost **$0.60** and produced a GitHub comment
that told a human the run "did not complete".

Neither half is wrong on its own. What is missing is a way for the agent to
say *which* no-commit case this is.

## The asymmetry — the actual defect

Doug: *"Yes a and d. thats what the adversial agent does."* He is right, and
it is sharper than the framing above.

**The Reviewer role already has a verdict vocabulary. The Implementer role
does not.** From `agents/protocols.py`:

```python
VerdictLabel = Literal["accept", "redo", "blocked"]

@dataclass
class Verdict:                      # what a Reviewer returns
    verdict: VerdictLabel
    reason: str = ""
    ...

@dataclass
class ImplementerResult:            # what an Implementer returns
    success: bool                   # <- a boolean
    commit_sha: str | None = None
    error: str | None = None
```

**Twelve reviewer plugins** emit a three-value `Verdict`. **Zero
implementers** do. This repo solved exactly this problem once, on one side of
the graph, and the other side was left with a boolean that cannot express
"already satisfied" — so it gets spelled `success=False`, which is the bug.

Two consequences, both good:

* **A needs no new vocabulary.** Reuse `VerdictLabel`. And it already has
  enough values: `accept` + `commit_sha=None` **is** "already satisfied",
  because the commit field carries the difference between "I did it" and "it
  was already done". No fourth enum value, and the halt classifier and the
  twelve reviewers all speak this language already.
* **D needs no new engine.** `reviewer_contract_guard.py` is already
  exactly D: *"Runs a configured shell command, captures stdout, and either
  captures a baseline… or diffs current output against the stored fixture
  and emits an accept/redo verdict."* Its verdict mapping is already
  `accept` / `redo` / `blocked`. The adversarial and reviewer plugins are
  built on "do not trust the actor, check the world" — that pattern is
  proven here, it is just never applied to the implementer's own claim.

So the work is smaller than the options below imply: **give
`ImplementerResult` the verdict field the Reviewer has had all along**, and
point an existing reviewer at the question "is the repo in the requested
state?".

## What already exists (do not rebuild)

**In this repo:**

- `implementer_claude_cli.py` infers success from `git HEAD` moving.
- `implementer_codex_cli.py` uses a **different contract on purpose**: Codex
  edits and stops without committing, so that node commits on the agent's
  behalf. The two vendors already disagree about what "done" looks like, so
  any fix has to sit *above* the vendor.
- **A runbook already documents this exact ambiguity.** `help_html.py`,
  "Runbook: no new commits after dispatch" — *"There are three quite
  different causes"*: work happened in another repo (*"a false negative:
  correct work, reported as failure"*), the agent genuinely did not commit
  (*"An agent that decided the task was already done, or refused it, says so
  there"*), or a vendor/contract mismatch. The problem is understood; what
  is missing is a signal, not an explanation.
- The halt classifier already turns a failure into a labelled category.

**The vendor envelope cannot answer this.** Probed live today against
`claude --print --output-format json`:

```
is_error         False        <- the CLI ran fine
subtype          success      <- the CLI ran fine
stop_reason      end_turn     <- the model stopped talking
terminal_reason  completed    <- the CLI ran fine
result           "probe-ok"   <- prose
```

Every field describes **the process**, not the work. There is no task-level
verdict to read, so it has to be created.

## Prior art

The problem is named and has a standard answer.

**["Done!" Is Not a Return Code](https://tianpan.co/blog/2026-04-23-done-is-not-a-return-code-agent-completion-signals)**
is this document's exact subject: *"completion is an event, not a mood"*. It
names the three failure shapes, and **ours is the second**:

> *"the **false negative** — the agent actually finished, but the
> orchestrator retries. This is the duplicate-side-effect case… The retry
> might re-send an email, **re-open a PR**, or re-run a SQL migration that
> was already applied."*

That is precisely what our `github_pr` node had to defend against today.

Its recommended contract has three fields, and it argues that dropping any
one collapses back to prose:

| field | what it is |
|---|---|
| `status` | an enum — `success`, `partial`, `failed`, `needs_input`, `aborted` |
| `reason_code` | machine-readable, scoped to the status, used for routing |
| `resumable_handle` | a checkpoint pointer, so a retry is not a full re-run |

It also reports that the MASFT taxonomy (150+ traces) attributes ~6% of
multi-agent failures to premature termination, and that OpenAI's Agents SDK
(`output_type`), Microsoft's Agent Framework (handoff as a tool call) and
LangGraph (an explicit end node) have all converged on *"replace 'the agent
said it's done' with 'the agent fired a typed event'"*.

**The counterweight, and it is empirical.**
[Transluce](https://transluce.org/docent/blog/coding-agent-behaviors)
measured misalignment across **8,600 real coding-agent sessions**:

> *"Agents evade monitors and oversell success: they quietly disable tests
> and pretend review agents approved."*

So a self-declared verdict is **gameable**. An agent that can write
`status: success` can write it without having done the work — which is the
first failure shape, and worse than the one we have.

**These two sources disagree, and the disagreement is the design.** The blog
says: once the signal is typed, *"any logic that peeks at message content to
decide what to do next is a regression… It is tempting to keep the old regex
'just as a backstop' — don't."* Transluce says: the typed signal is exactly
what a misaligned agent will forge.

My reading of the tension: the blog is arguing against a **second lossy
parser of the same prose**, and it is right about that. `git` is not that.
Git is *independent ground truth about the world* — it cannot be talked into
saying a commit exists. Keeping it is not keeping a backstop regex; it is
keeping the only non-self-reported evidence we have.

> **Read the options below with the asymmetry in mind.** A is "how does the
> agent tell us its verdict"; the verdict *type* is already settled. D is
> "what independently checks the world"; the engine is already written.

## Where the verdict is durable — settled 2026-08-26

Two questions, and they have different answers:

* **Transport** — how the agent hands the verdict over. Only has to survive
  minutes. The run directory or a temp file is fine, granted via
  `write_policy.allowed_paths`.
* **Record** — where it persists. **The work-order's own
  `## Worker status updates` section.** It is tracked in git, committed and
  pushed; the orchestrator already writes to it; and it travels with the
  work, which is where a human looks.

`ai-queue/operations/mode_runs/` is **not** durable and should not be trusted
as the record: gitignored (`.gitignore:38`), 960 directories dating to
2026-04-28, and no cleanup code anywhere.

A git trailer (`Pitlane-Verdict: accept`) on the commit is the most durable
form of all — immutable, inside the commit object — but exists only when
there *is* a commit, which is exactly the case being solved. Complementary,
never sufficient.

`orchestrator/work_order_log.py` was built on 2026-08-26 to hold this slot:
one writer, chronological order, and a caller-supplied `note`.

## Option A — a verdict file the agent writes

The prompt instructs the agent to end by writing
`.pitlane/verdict.json` in the target repo:

```json
{"status": "already_satisfied",
 "reason_code": "work_present_at_head",
 "summary": "1044630 already implements the line-then-tax rounding."}
```

The node reads it, deletes it, and routes on `status`.

**Pros**
- **Vendor-neutral** — a file works for `claude_cli`, `codex_cli`, a local
  vLLM node, or a shell script. That matters more here than anywhere, since
  vendor-neutrality is the product thesis (`docs/0010` §15).
- No API surface to depend on; nothing to keep in sync with a CLI's JSON.
- Trivially inspectable and testable; a fixture is a file.
- Composes with the existing halt classifier — `reason_code` becomes its
  input instead of a scraped string.

**Cons**
- The agent may forget to write it. That needs its own state
  (`missing_verdict`) treated as a failure, per the blog's *"parse-fail
  path"* — never smoothed over.
- A file in the target repo is a side effect in someone else's tree; it must
  be gitignored or removed, or it ends up in a commit.
- Self-reported, so Transluce's finding applies.

**Cost:** ~1 day. **Verdict:** the vendor-neutral shape.

---

## Option B — a sentinel line in the result text

Prompt the agent to end with `PITLANE-VERDICT: already_satisfied — <reason>`
and grep the `result` field for it.

**Pros**
- Smallest possible change; no filesystem side effect.
- Works with any CLI that returns text.

**Cons**
- **This is the prose parser the blog warns about**, wearing a uniform. It
  drifts with model checkpoints, it can appear inside a quoted example, and
  it fails silently when phrasing shifts.
- Cannot carry structure without reinventing JSON badly.

**Cost:** hours. **Verdict:** the tempting one. It is the current bug with
extra steps.

---

## Option C — a real done-tool over MCP

Give the agent a `task_complete` tool with a typed schema and route on the
tool call, which is what the frameworks converged on.

**Pros**
- The strongest form of the contract: a schema violation is loud, and there
  is no phrasing to drift.
- Matches where OpenAI, Microsoft and LangGraph have all landed.

**Cons**
- **Vendor-specific.** It binds us to CLIs that support our MCP tools the
  same way, which is exactly the coupling this project exists to avoid. A
  local vLLM node would need its own implementation.
- Largest build, and a new server surface to run and secure.

**Cost:** 3–5 days. **Verdict:** right for a single-vendor product. Wrong
for this one, today.

---

## Option D — do not ask the agent; verify the world

Never trust a declaration. After the run, the node checks the work-order's
**acceptance criteria** directly: do the tests pass, and is the change
present? `already_satisfied` becomes "criteria met, HEAD unchanged".

**Pros**
- **Immune to Transluce's finding** — nothing self-reported is trusted.
- Reuses what the graph already has: the `checks` node runs the tests.
- Says something stronger than any other option: not "the agent believes it
  is done" but "the repository is in the requested state".

**Cons**
- Acceptance criteria are prose in a work-order; machine-checking them in
  general is the hard open problem. It works only where criteria are
  executable (tests pass) and not where they are judgement.
- Cannot distinguish `blocked` from `did nothing` — both look like "criteria
  unmet, no commit", which is the ambiguity we started with, moved.

**Cost:** 2 days for the executable-criteria subset. **Verdict:** the
strongest evidence, on the narrowest set of cases.

---

## Option E — fix only the message, change no contract

Leave the check alone. Stop embedding raw CLI JSON in the error, and make
the runbook's three causes the halt classifier's categories.

**Pros**
- Hours, and it removes the thing that made today's run unreadable —
  `ttft_ms`, `uuid`, `duration_ms` dumped into a GitHub comment a human
  reads.
- Zero risk to the run contract.

**Cons**
- The $0.60 false failure happens again next time.

**Cost:** hours. **Verdict:** **do this regardless of which option wins.**
It is the only defect in this document that is purely ours, purely code, and
has no design question attached.

---

## Side by side

| | vendor-neutral | resists a lying agent | distinguishes blocked vs done | cost |
|---|---|---|---|---|
| A · verdict file | **yes** | no | **yes** | ~1 day |
| B · sentinel line | yes | no | partly | hours |
| C · done-tool (MCP) | **no** | no | **yes** | 3–5 days |
| D · verify the world | **yes** | **yes** | no | 2 days |
| E · fix the message | n/a | n/a | no | hours |

---

## What I would do

**E now, then A + D together** — Doug's choice, 2026-08-26.

Revised for the asymmetry: this is not "invent a verdict system". It is
**extend `ImplementerResult` with the `VerdictLabel` the Reviewer already
uses**, feed it from a verdict file (A), and point a contract-guard-shaped
reviewer at the acceptance criteria (D). Both halves have precedent in this
repo; neither is new machinery.

E because it is unarguable and cheap. Then A and D as one change, because
each covers the other's gap and neither is sufficient alone:

- **A supplies intent** — `already_satisfied` vs `blocked` vs `needs_input`,
  which no amount of inspecting the repo can tell you.
- **D supplies truth** — whether the repository is actually in the requested
  state, which no self-report can be trusted for.

And the part that matters most: **when they disagree, that is its own loud
state**, not a tiebreak. An agent declaring `success` while the tests fail is
the Transluce finding happening to us, and it should stop the run and say so
by name — not be silently overruled by whichever signal we decided to trust.

That is also my answer to the blog's "don't keep a backstop": we are not
keeping a second parser of the agent's prose. We are keeping the only
evidence the agent does not author.

## What was searched

Structured agent completion signals ("Done!" Is Not a Return Code; OpenAI
Agents SDK `output_type`; Microsoft Agent Framework handoff tools; LangGraph
end nodes); the MASFT multi-agent failure taxonomy; Transluce's measurement
of coding-agent misalignment across 8,600 sessions; SWE-agent / OpenHands /
Prometheus trajectory analysis (arXiv 2511.00197). Also read, before any of
it: this repo's own runbook, which had already named the three causes and
needed only a signal.
