# Configuration

`server/config/asr.yaml` and `server/config/llm.yaml` are machine-local files.
They are intentionally ignored by Git. Start from the matching `*.example.yaml`
templates and keep credentials in environment variables.

## ASR routing

The default public template uses this order:

1. `local_funasr`: a local FunASR OpenAI-compatible endpoint.
2. `aliyun_fun_asr`: Alibaba Cloud Model Studio Fun-ASR.

The adapter always returns the same internal contract: full text, duration,
sentence timestamps, optional word timestamps, confidence flags, and
non-secret artifact metadata.

### Local FunASR

FunASR exposes `POST /v1/audio/transcriptions`. The project uses port `8001`
because its own FastAPI service uses port `8000`.

```powershell
# Use a separate Python 3.10–3.12 environment for the ASR runtime.
py -3.11 -m venv .venv-funasr
.\.venv-funasr\Scripts\python -m pip install --upgrade pip

# Install the PyTorch build suitable for your CUDA driver first, then:
.\.venv-funasr\Scripts\python -m pip install --upgrade funasr fastapi uvicorn python-multipart
.\.venv-funasr\Scripts\funasr-server --model fun-asr-nano --device cuda --port 8001
```

For a lighter first run, replace `fun-asr-nano` with `sensevoice` in both the
server command and `asr.yaml`. Verify the service before starting a practice:

```powershell
Invoke-RestMethod http://127.0.0.1:8001/health
```

Official references:

- [FunASR OpenAI-compatible server](https://modelscope.github.io/FunASR/agent.html)
- [FunASR repository and model list](https://github.com/modelscope/FunASR)

### Alibaba Cloud Fun-ASR

Set the credentials in the process environment, then enable the backend in
`asr.yaml`:

```powershell
$env:DASHSCOPE_API_KEY = "your-key"
$env:ALIYUN_BAILIAN_WORKSPACE_ID = "your-workspace-id"
```

The cloud adapter performs the complete file workflow:

1. request a temporary upload policy;
2. upload the browser recording to temporary OSS storage;
3. submit an asynchronous `fun-asr` task;
4. poll until the task reaches a terminal state;
5. download and normalize sentence/word timestamps.

Temporary uploads expire after 48 hours and are intended for development or
low-volume personal use. A production deployment should replace this step with
an application-owned OSS bucket.

Official references:

- [Fun-ASR recorded-speech HTTP API](https://help.aliyun.com/zh/model-studio/fun-asr-recorded-speech-recognition-http-api)
- [Upload a local file to temporary storage](https://help.aliyun.com/zh/model-studio/get-temporary-file-url)

## LLM routing

The LLM layer accepts any OpenAI-compatible `/chat/completions` service. The
example configuration calls the local endpoint first and falls back to the
DeepSeek API if the local service cannot complete the request.

```powershell
Copy-Item server\config\llm.example.yaml server\config\llm.yaml
$env:DEEPSEEK_API_KEY = "your-key"
```

Each provider can map `segmenter`, `judge`, and `report` to different models.
The legacy single-provider `llm_api.yaml` remains supported during migration.

## Local data

The application creates runtime files under `data/`:

- `data/app.db`: SQLite history;
- `data/sessions/`: recordings, transcripts, intermediate JSON, and reports;
- `data/offline_runs/`: offline pipeline artifacts;
- `data/topics/`: an optional full local topic bank.

None of these paths are committed. A fresh clone automatically falls back to
`examples/topics.sample.json`; the frontend report demo lives in
`web/src/mock/`.
