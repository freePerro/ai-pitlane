# RTX 5060 Local Model

This compose file runs the small `local_5060` OpenAI-compatible model endpoint
used by the Red Team graph.

```bash
cd infra/local_5060
docker compose up -d
curl http://127.0.0.1:11441/v1/models
```

Defaults:

- Container: `local_5060`
- Port: `11441`
- Served alias: `local_5060`
- Image: `ghcr.io/ggml-org/llama.cpp:server-cuda`
- Model: `ggml-org/gemma-4-E4B-it-GGUF:Q4_K_M`
- GPU device: `1`

Override the GPU or model with environment variables:

```bash
LOCAL_5060_GPU=0 LOCAL_5060_MODEL=ggml-org/gemma-4-E4B-it-GGUF:Q4_K_M \
  docker compose up -d
```
