# Local model stack on the RTX 3090 (2026-08-30)

One 24 GB card, three vLLM models, one resident at a time. `llama-swap` on
`127.0.0.1:11440` is the only address anything in ai-pitlane needs to know;
it starts and stops the Docker containers behind each model id and speaks
both the OpenAI and Anthropic APIs. The `gemma-4-26b-a4b` alias keeps the
existing `reviewer/local_ai` and `plan_deep` callers working unchanged.

```mermaid
flowchart LR
    subgraph callers
        R[reviewer/local_ai<br/>model: gemma-4-26b-a4b]
        B[llm-stack-bakeoff graph<br/>python_script nodes]
        P[~/.claude plan_deep<br/>gemma helper]
        C[Claude Code<br/>ANTHROPIC_BASE_URL]
    end
    R --> S
    B --> S
    P --> S
    C -->|/v1/messages| S
    S["llama-swap :11440<br/>~/llm-stack/config/llama-swap.yaml"]
    S -->|docker run, one at a time| Q
    S -->|docker run, one at a time| O
    S -->|docker run, one at a time| D
    subgraph gpu["RTX 3090 · 24 GB · PCI 01:00.0 · 250 W"]
        Q["qwen3.8-27b<br/>syv-ai vLLM 0.27.1 fork<br/>W4A16 + DFlash2, 64k ctx"]
        O["ornith-1.5-35b (Tiel base)<br/>vLLM 0.28.0, AutoRound int4 + MTP<br/>32k ctx"]
        D["diffusiongemma-26b<br/>vLLM 0.28.0, AWQ-INT4<br/>block diffusion, 32k ctx"]
    end
```

## Why these three

| model | role in the stack | what it is good at | cost |
|---|---|---|---|
| Qwen3.8-27B | default coder / reviewer | hardest tickets; Terminal-Bench 73; vision | dense: ~105–130 tok/s on this lane, 4–5 min cold start |
| Ornith-1.5-35B-A3B | fast coder | 3 B active; multi-turn repair; MTP ~2.6 tok/step | 20.9 GB weights, so ~32 k ctx on one card |
| DiffusionGemma-26B-A4B | experiment | block-diffusion decode, 15–20 tok/forward pass | weaker than Gemma-4-26B on every benchmark; here to measure |

## Operating rules

- Only one container may hold the GPU. `llama-swap` enforces that; do not
  `docker run` a model by hand while it is running.
- Cold start is minutes, not seconds (torch.compile, CUDA graphs). Set node
  `timeout_s` accordingly (the bake-off graph uses 1500 s).
- The desktop must stay off the 3090 (Mutter primary = 5060 via udev rule).
  If `nvidia-smi` shows gnome-shell with hundreds of MiB on GPU 0, the
  memory gate for the Qwen container will fail.
- Files: `~/llm-stack/{config/llama-swap.yaml, bin/bench.py, bin/start-swap.sh, models/, logs/}`.

## The bake-off graph

`ai-queue/operations/projects/llm-stack-bakeoff.graph.json` — probe →
bench_qwen → bench_ornith → bench_dgemma → summary, all `python_script`
nodes, `$0.00` hard cap. Writes `ai-queue/llm-stack/bakeoff.md`.
