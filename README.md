# ScreenScribe

Local Windows GUI automation agent powered by `Qwen3.5-9b` via `llama-server` (CUDA 12).

## Quick Start

1. **Start the local Qwen3.5-9b server** (port `8005`):
   - Double-click or run `serve_qwen.bat`
   - Endpoint: `http://127.0.0.1:8005/v1` (OpenAI-compatible, multimodal)

2. **Start the ScreenScribe app** (port `8008`):
   - Double-click or run `run_app.bat`, or run:
     ```powershell
     uv run main.py
     ```
   - Open `http://localhost:8008`

## Environment Variables (Optional)

| Variable | Default | Description |
|---|---|---|
| `LLM_BASE_URL` | `http://127.0.0.1:8005/v1` | OpenAI-compatible base URL |
| `LLM_API_KEY` | `local` | API key for the LLM server |
| `BRAIN_MODEL` | `Qwen3.5-9b` | Model used to decide the next step |
| `VISION_MODEL` | `Qwen3.5-9b` | Model used to locate UI coordinates |
| `ENABLE_THINKING` | `0` | Set `1` to enable Qwen3.5 thinking mode |
