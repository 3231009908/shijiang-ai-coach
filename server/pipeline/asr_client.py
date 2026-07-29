"""FireRedASR2S adapter.

The public contract of this module is:

    transcribe(audio_path) -> {
        "text": str,
        "duration_s": float,
        "segments": [
            {"start": float, "end": float, "text": str,
             "conf": float | None, "low_conf": bool}
        ],
        ...
    }

FireRedASR2S is installed in a separate conda environment on this machine.  The
``local_cli`` transport invokes the same Python entry point as
``run_prepare_audio.bat`` while giving every request its own input/output
directories.  A copy of the uploaded audio is staged first because the FireRed
batch script archives (moves) all files that it processes.
"""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from ..config.settings import load_asr_config


_FIRERED_SUPPORTED_EXTENSIONS = {".wav", ".mp3", ".mp4"}
_LOCAL_INFERENCE_LOCK = threading.Lock()
_ACTIVE_PROCESSES: set[subprocess.Popen[str]] = set()
_ACTIVE_PROCESSES_LOCK = threading.Lock()
_SHUTTING_DOWN = threading.Event()


class AsrError(RuntimeError):
    """Base error raised by the ASR adapter."""


class AsrConfigError(AsrError):
    """The ASR configuration is incomplete or points to missing files."""


class AsrExecutionError(AsrError):
    """The configured ASR process failed or produced an invalid result."""


def describe_asr_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a secret-free configuration summary for diagnostics."""

    cfg = config or load_asr_config()
    backends = cfg.get("backends")
    if isinstance(backends, dict):
        routing = cfg.get("routing")
        order = (
            routing.get("order")
            if isinstance(routing, dict) and isinstance(routing.get("order"), list)
            else list(backends)
        )
        enabled = [
            {
                "name": str(name),
                "type": str(backends[name].get("type") or "unknown"),
            }
            for name in order
            if isinstance(backends.get(name), dict)
            and backends[name].get("enabled", True) is not False
        ]
        return {"status": "configured", "backends": enabled}
    return {
        "status": "configured",
        "backends": [
            {
                "name": str(cfg.get("provider") or "legacy"),
                "type": str(cfg.get("transport") or "unknown"),
            }
        ],
    }


def transcribe(audio_path: str | os.PathLike[str]) -> dict[str, Any]:
    """Transcribe one local audio file using local-first backend routing."""

    source = Path(audio_path).resolve()
    if not source.is_file():
        raise AsrExecutionError(f"音频文件不存在：{source}")

    cfg = load_asr_config()
    backends = cfg.get("backends")
    if isinstance(backends, dict):
        return _transcribe_routed(source, cfg, backends)

    # Backward compatibility for the original FireRed/single-HTTP config.
    transport = str(cfg.get("transport", "http")).lower()
    if transport == "local_cli":
        return _transcribe_local_cli(source, cfg)
    if transport == "http":
        return _transcribe_http(source, cfg)
    raise AsrConfigError(f"不支持的 ASR transport：{transport}")


def _transcribe_routed(
    source: Path,
    root_cfg: dict[str, Any],
    backends: dict[str, Any],
) -> dict[str, Any]:
    routing = root_cfg.get("routing")
    order_value = routing.get("order") if isinstance(routing, dict) else None
    if order_value is None:
        order = list(backends)
    elif isinstance(order_value, list):
        order = [str(item) for item in order_value]
    else:
        raise AsrConfigError("asr.yaml 的 routing.order 必须是数组")

    enabled: list[tuple[str, dict[str, Any]]] = []
    for name in order:
        backend = backends.get(name)
        if not isinstance(backend, dict):
            raise AsrConfigError(f"ASR 后端 {name} 不存在或不是对象")
        if backend.get("enabled", True) is False:
            continue
        merged = {
            key: value
            for key, value in root_cfg.items()
            if key not in {"backends", "routing"}
        }
        merged.update(backend)
        merged["_backend_name"] = name
        enabled.append((name, merged))
    if not enabled:
        raise AsrConfigError("ASR 配置没有启用任何后端")

    last_error: AsrError | None = None
    for _, backend in enabled:
        backend_type = str(backend.get("type") or "").lower()
        try:
            if backend_type == "funasr_openai":
                return _transcribe_funasr_openai(source, backend)
            if backend_type == "aliyun_fun_asr":
                return _transcribe_aliyun_fun_asr(source, backend)
            if backend_type == "legacy_local_cli":
                return _transcribe_local_cli(source, backend)
            if backend_type == "generic_http":
                return _transcribe_http(source, backend)
            raise AsrConfigError(f"不支持的 ASR 后端类型：{backend_type or '未填写'}")
        except AsrError as exc:
            last_error = exc

    if last_error is None:
        raise AsrConfigError("ASR 配置没有可调用的后端")
    if len(enabled) == 1:
        raise last_error
    names = "、".join(name for name, _ in enabled)
    raise AsrExecutionError(f"所有已启用的 ASR 后端均失败（{names}）") from last_error


def _transcribe_local_cli(source: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    local_cfg = cfg.get("local_cli")
    if not isinstance(local_cfg, dict):
        raise AsrConfigError("asr.yaml 缺少 local_cli 配置")

    project_dir = _required_dir(local_cfg, "project_dir")
    python_executable = _required_file(local_cfg, "python_executable")
    script = _required_file(local_cfg, "script")
    ffmpeg = _required_file(local_cfg, "ffmpeg")
    asr_model_dir = _required_dir(local_cfg, "asr_model_dir")
    vad_model_dir = _required_dir(local_cfg, "vad_model_dir")

    job_root = source.parent / "asr" / uuid.uuid4().hex[:12]
    input_dir = job_root / "input"
    converted_dir = job_root / "wav_16k"
    result_dir = job_root / "result"
    input_dir.mkdir(parents=True, exist_ok=False)
    converted_dir.mkdir(parents=True, exist_ok=True)
    result_dir.mkdir(parents=True, exist_ok=True)

    staged_input = _stage_audio(source, input_dir, ffmpeg, cfg)
    timeout_s = float(cfg.get("timeout_seconds", 3600))
    command = [
        str(python_executable),
        str(script),
        "--input-dir",
        str(input_dir),
        "--output-dir",
        str(converted_dir),
        "--result-dir",
        str(result_dir),
        "--ffmpeg",
        str(ffmpeg),
        "--asr-model-dir",
        str(asr_model_dir),
        "--vad-model-dir",
        str(vad_model_dir),
        "--asr-batch-size",
        str(int(local_cfg.get("asr_batch_size", 4))),
        "--asr-use-gpu",
        str(int(bool(local_cfg.get("asr_use_gpu", True)))),
        "--vad-use-gpu",
        str(int(bool(local_cfg.get("vad_use_gpu", True)))),
        "--asr-use-half",
        str(int(bool(local_cfg.get("asr_use_half", False)))),
    ]

    # A single FireRed model already occupies most of the available 8 GB VRAM.
    # Serialising jobs also prevents result mixing if uvicorn receives two
    # uploads at nearly the same time.
    try:
        with _LOCAL_INFERENCE_LOCK:
            if _SHUTTING_DOWN.is_set():
                raise AsrExecutionError("服务正在关闭，ASR 任务已取消")
            completed = _run_managed_command(
                command,
                cwd=project_dir,
                timeout=timeout_s,
            )
    except subprocess.TimeoutExpired as exc:
        raise AsrExecutionError(f"FireRedASR2S 处理超时（{timeout_s:g} 秒）") from exc
    except OSError as exc:
        raise AsrExecutionError(f"无法启动 FireRedASR2S：{exc}") from exc

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        if len(detail) > 2000:
            detail = detail[-2000:]
        raise AsrExecutionError(
            f"FireRedASR2S 运行失败（退出码 {completed.returncode}）"
            + (f"：{detail}" if detail else "")
        )

    result_file = result_dir / "result.jsonl"
    raw_result = _read_single_result(result_file, staged_input.stem)
    textgrid_path = _required_artifact(
        result_dir / "asr_tg", f"{staged_input.stem}.TextGrid", "TextGrid"
    )
    srt_path = _required_artifact(
        result_dir / "asr_srt", f"{staged_input.stem}.srt", "SRT"
    )
    wav_16k_path = _required_artifact(
        converted_dir / "history", f"{staged_input.stem}.wav", "16 kHz WAV"
    )
    artifacts = {
        "work_dir": str(job_root),
        "result_jsonl": str(result_file),
        "textgrid": str(textgrid_path),
        "srt": str(srt_path),
        "wav_16k": str(wav_16k_path),
    }
    return _normalise_result(raw_result, cfg, artifacts)


def _run_managed_command(
    command: list[str],
    *,
    cwd: Path,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run FireRed while retaining a handle for graceful server shutdown."""

    with _ACTIVE_PROCESSES_LOCK:
        if _SHUTTING_DOWN.is_set():
            raise AsrExecutionError("服务正在关闭，ASR 任务已取消")
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        _ACTIVE_PROCESSES.add(process)
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        return subprocess.CompletedProcess(
            command,
            process.returncode,
            stdout,
            stderr,
        )
    finally:
        with _ACTIVE_PROCESSES_LOCK:
            _ACTIVE_PROCESSES.discard(process)


def shutdown_local_asr(timeout_s: float = 5.0) -> None:
    """Terminate active local FireRed children during FastAPI shutdown/reload."""

    _SHUTTING_DOWN.set()
    with _ACTIVE_PROCESSES_LOCK:
        processes = list(_ACTIVE_PROCESSES)
    for process in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    deadline = time.monotonic() + timeout_s
    for process in processes:
        if process.poll() is not None:
            continue
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass


def startup_local_asr() -> None:
    """Allow local jobs in a freshly started FastAPI process."""

    _SHUTTING_DOWN.clear()


def _transcribe_http(source: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    http_cfg = cfg.get("http")
    if not isinstance(http_cfg, dict):
        # Backward compatibility with the original flat endpoint setting.
        http_cfg = {"endpoint": cfg.get("endpoint")}
    endpoint = str(http_cfg.get("endpoint") or "").rstrip("/")
    if not endpoint:
        raise AsrConfigError("asr.yaml 缺少 http.endpoint")
    path = str(http_cfg.get("path", "/transcribe"))
    field_name = str(http_cfg.get("file_field", "audio"))
    timeout_s = float(cfg.get("timeout_seconds", 600))

    try:
        with httpx.Client(timeout=timeout_s) as client:
            with source.open("rb") as audio_file:
                response = client.post(
                    f"{endpoint}{path}",
                    files={field_name: (source.name, audio_file, "application/octet-stream")},
                )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AsrExecutionError(f"ASR HTTP 请求失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise AsrExecutionError("ASR HTTP 响应不是 JSON object")
    return _normalise_result(payload, cfg, {})


def _config_secret(
    config: dict[str, Any],
    *,
    value_key: str,
    env_key: str,
    required: bool = True,
) -> str:
    value = str(config.get(value_key) or "").strip()
    env_name = str(config.get(env_key) or "").strip()
    if not value and env_name:
        value = os.getenv(env_name, "").strip()
    if required and not value:
        raise AsrConfigError(
            f"ASR 后端缺少 {value_key}；请设置 {env_name or env_key}"
        )
    return value


def _transcribe_funasr_openai(
    source: Path,
    cfg: dict[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Call FunASR's local OpenAI-compatible transcription endpoint."""

    base_url = str(cfg.get("base_url") or "").rstrip("/")
    if not base_url:
        raise AsrConfigError("FunASR 本地后端缺少 base_url")
    model = str(cfg.get("model") or "sensevoice").strip()
    response_format = str(cfg.get("response_format") or "verbose_json").strip()
    timeout_s = float(cfg.get("timeout_seconds", 900))
    headers: dict[str, str] = {}
    api_key = _config_secret(
        cfg,
        value_key="api_key",
        env_key="api_key_env",
        required=False,
    )
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    form = {"model": model, "response_format": response_format}
    language = str(cfg.get("language") or "").strip()
    if language:
        form["language"] = language
    try:
        with httpx.Client(
            timeout=timeout_s,
            transport=transport,
            trust_env=False,
        ) as client:
            with source.open("rb") as audio_file:
                response = client.post(
                    f"{base_url}/audio/transcriptions",
                    headers=headers,
                    data=form,
                    files={
                        "file": (
                            source.name,
                            audio_file,
                            mimetypes.guess_type(source.name)[0]
                            or "application/octet-stream",
                        )
                    },
                )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AsrExecutionError("无法连接本地 FunASR 服务或响应无效") from exc
    if not isinstance(payload, dict):
        raise AsrExecutionError("本地 FunASR 响应不是 JSON object")

    common = _funasr_openai_to_common(payload)
    normalise_cfg = {
        **cfg,
        "provider": str(cfg.get("_backend_name") or "local_funasr"),
        "transport": "funasr_openai",
    }
    return _normalise_result(common, normalise_cfg, {})


def _funasr_openai_to_common(payload: dict[str, Any]) -> dict[str, Any]:
    """Map verbose_json and FunASR sentence_info variants to the app schema."""

    duration_value = payload.get("duration", payload.get("duration_s"))
    duration_s = None if duration_value is None else float(duration_value)
    source_segments = payload.get("segments")
    sentence_info = payload.get("sentence_info")
    using_sentence_info = not isinstance(source_segments, list) and isinstance(
        sentence_info, list
    )
    if using_sentence_info:
        source_segments = sentence_info
    if not isinstance(source_segments, list):
        source_segments = []

    segments: list[dict[str, Any]] = []
    for item in source_segments:
        if not isinstance(item, dict):
            continue
        if item.get("begin_time") is not None or item.get("end_time") is not None:
            start = float(item.get("begin_time") or 0) / 1000.0
            end = float(item.get("end_time") or 0) / 1000.0
        else:
            start = float(item.get("start") or 0)
            end = float(item.get("end") or start)
            if using_sentence_info:
                start /= 1000.0
                end /= 1000.0
        segments.append(
            {
                "start": start,
                "end": end,
                "text": str(item.get("text") or ""),
                "conf": item.get("conf", item.get("confidence")),
            }
        )

    text = str(payload.get("text") or "")
    if not segments and text and duration_s is not None:
        segments = [{"start": 0.0, "end": duration_s, "text": text, "conf": None}]

    words: list[dict[str, Any]] = []
    for item in payload.get("words") or []:
        if not isinstance(item, dict):
            continue
        words.append(
            {
                "start": float(item.get("start") or 0),
                "end": float(item.get("end") or item.get("start") or 0),
                "text": str(item.get("word", item.get("text", ""))),
            }
        )
    return {
        "text": text,
        "duration_s": duration_s,
        "segments": segments,
        "words": words,
    }


def _aliyun_endpoint(config: dict[str, Any]) -> str:
    explicit = str(config.get("base_url") or "").rstrip("/")
    if explicit:
        return explicit
    workspace_id = _config_secret(
        config,
        value_key="workspace_id",
        env_key="workspace_id_env",
    )
    region = str(config.get("region") or "cn-beijing")
    region_hosts = {
        "cn-beijing": "cn-beijing.maas.aliyuncs.com",
        "ap-southeast-1": "ap-southeast-1.maas.aliyuncs.com",
    }
    host = region_hosts.get(region)
    if host is None:
        raise AsrConfigError(f"不支持的阿里云百炼地域：{region}")
    return f"https://{workspace_id}.{host}/api/v1"


def _transcribe_aliyun_fun_asr(
    source: Path,
    cfg: dict[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Upload a local recording, run cloud Fun-ASR, and poll for its result."""

    api_key = _config_secret(
        cfg,
        value_key="api_key",
        env_key="api_key_env",
    )
    model = str(cfg.get("model") or "fun-asr").strip()
    timeout_s = float(cfg.get("timeout_seconds", 900))
    poll_interval_s = max(0.1, float(cfg.get("poll_interval_seconds", 1.5)))
    base_url = _aliyun_endpoint(cfg)
    region = str(cfg.get("region") or "cn-beijing")
    upload_policy_url = str(cfg.get("upload_policy_url") or "").strip()
    if not upload_policy_url:
        dashscope_host = (
            "dashscope-intl.aliyuncs.com"
            if region == "ap-southeast-1"
            else "dashscope.aliyuncs.com"
        )
        upload_policy_url = f"https://{dashscope_host}/api/v1/uploads"

    auth_headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(
            timeout=timeout_s,
            transport=transport,
            trust_env=False,
        ) as client:
            temporary_url = _upload_to_dashscope_temporary_storage(
                client,
                source,
                model=model,
                policy_url=upload_policy_url,
                headers=auth_headers,
            )
            submit_headers = {
                **auth_headers,
                "X-DashScope-Async": "enable",
                "X-DashScope-OssResourceResolve": "enable",
            }
            parameters: dict[str, Any] = {
                "channel_id": [int(cfg.get("channel_id", 0))]
            }
            language = str(cfg.get("language") or "").strip()
            if language:
                parameters["language_hints"] = [language]
            if cfg.get("diarization_enabled"):
                parameters["diarization_enabled"] = True
                if cfg.get("speaker_count") is not None:
                    parameters["speaker_count"] = int(cfg["speaker_count"])

            response = client.post(
                f"{base_url}/services/audio/asr/transcription",
                headers=submit_headers,
                json={
                    "model": model,
                    "input": {"file_urls": [temporary_url]},
                    "parameters": parameters,
                },
            )
            response.raise_for_status()
            submitted = response.json()
            task_id = str(submitted["output"]["task_id"])
            result_summary = _poll_aliyun_task(
                client,
                base_url=base_url,
                task_id=task_id,
                headers=auth_headers,
                timeout_s=timeout_s,
                poll_interval_s=poll_interval_s,
            )
            transcription_url = _aliyun_transcription_url(result_summary)
            transcription_response = client.get(transcription_url)
            transcription_response.raise_for_status()
            transcription = transcription_response.json()
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise AsrExecutionError("阿里云 Fun-ASR 请求失败或响应结构无效") from exc
    if not isinstance(transcription, dict):
        raise AsrExecutionError("阿里云 Fun-ASR 转写结果不是 JSON object")

    common = _aliyun_transcription_to_common(transcription)
    normalise_cfg = {
        **cfg,
        "provider": str(cfg.get("_backend_name") or "aliyun_fun_asr"),
        "transport": "aliyun_fun_asr",
    }
    return _normalise_result(
        common,
        normalise_cfg,
        {"cloud_task_id": task_id},
    )


def _upload_to_dashscope_temporary_storage(
    client: httpx.Client,
    source: Path,
    *,
    model: str,
    policy_url: str,
    headers: dict[str, str],
) -> str:
    policy_response = client.get(
        policy_url,
        headers=headers,
        params={"action": "getPolicy", "model": model},
    )
    policy_response.raise_for_status()
    policy = policy_response.json()["data"]
    max_file_size_mb = float(policy.get("max_file_size_mb") or 0)
    if max_file_size_mb and source.stat().st_size > max_file_size_mb * 1024 * 1024:
        raise AsrExecutionError(
            f"录音超过临时上传限制（{max_file_size_mb:g} MB）"
        )

    upload_dir = str(policy["upload_dir"]).strip("/")
    safe_suffix = source.suffix.lower() if source.suffix else ".bin"
    object_key = f"{upload_dir}/{uuid.uuid4().hex}{safe_suffix}"
    form = {
        "OSSAccessKeyId": str(policy["oss_access_key_id"]),
        "policy": str(policy["policy"]),
        "Signature": str(policy["signature"]),
        "key": object_key,
        "x-oss-object-acl": str(policy["x_oss_object_acl"]),
        "x-oss-forbid-overwrite": str(policy["x_oss_forbid_overwrite"]),
        "success_action_status": "200",
    }
    with source.open("rb") as audio_file:
        upload_response = client.post(
            str(policy["upload_host"]),
            data=form,
            files={
                "file": (
                    source.name,
                    audio_file,
                    mimetypes.guess_type(source.name)[0]
                    or "application/octet-stream",
                )
            },
        )
    upload_response.raise_for_status()
    return f"oss://{object_key}"


def _poll_aliyun_task(
    client: httpx.Client,
    *,
    base_url: str,
    task_id: str,
    headers: dict[str, str],
    timeout_s: float,
    poll_interval_s: float,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while True:
        response = client.get(
            f"{base_url}/tasks/{task_id}",
            headers=headers,
        )
        response.raise_for_status()
        body = response.json()
        output = body.get("output", body)
        if not isinstance(output, dict):
            raise AsrExecutionError("阿里云 Fun-ASR 任务响应缺少 output")
        status = str(output.get("task_status") or "").upper()
        if status == "SUCCEEDED":
            return output
        if status in {"FAILED", "CANCELED", "UNKNOWN"}:
            raise AsrExecutionError(f"阿里云 Fun-ASR 任务结束：{status}")
        if time.monotonic() >= deadline:
            raise AsrExecutionError(f"阿里云 Fun-ASR 处理超时（{timeout_s:g} 秒）")
        time.sleep(min(poll_interval_s, max(0.0, deadline - time.monotonic())))


def _aliyun_transcription_url(output: dict[str, Any]) -> str:
    results = output.get("results")
    if not isinstance(results, list) or not results:
        raise AsrExecutionError("阿里云 Fun-ASR 任务没有返回文件结果")
    first = results[0]
    if not isinstance(first, dict) or first.get("subtask_status") != "SUCCEEDED":
        raise AsrExecutionError("阿里云 Fun-ASR 文件子任务失败")
    url = str(first.get("transcription_url") or "")
    if not url:
        raise AsrExecutionError("阿里云 Fun-ASR 未返回转写下载地址")
    return url


def _aliyun_transcription_to_common(payload: dict[str, Any]) -> dict[str, Any]:
    properties = payload.get("properties")
    duration_ms = (
        properties.get("original_duration_in_milliseconds")
        if isinstance(properties, dict)
        else None
    )
    transcripts = payload.get("transcripts")
    if not isinstance(transcripts, list) or not transcripts:
        raise AsrExecutionError("阿里云 Fun-ASR 转写结果缺少 transcripts")

    texts: list[str] = []
    segments: list[dict[str, Any]] = []
    words: list[dict[str, Any]] = []
    for transcript in transcripts:
        if not isinstance(transcript, dict):
            continue
        transcript_text = str(transcript.get("text") or "")
        if transcript_text:
            texts.append(transcript_text)
        for sentence in transcript.get("sentences") or []:
            if not isinstance(sentence, dict):
                continue
            segments.append(
                {
                    "start_ms": float(sentence.get("begin_time") or 0),
                    "end_ms": float(sentence.get("end_time") or 0),
                    "text": str(sentence.get("text") or ""),
                    "speaker_id": sentence.get("speaker_id"),
                }
            )
            for word in sentence.get("words") or []:
                if not isinstance(word, dict):
                    continue
                words.append(
                    {
                        "start_ms": float(word.get("begin_time") or 0),
                        "end_ms": float(word.get("end_time") or 0),
                        "text": (
                            str(word.get("text") or "")
                            + str(word.get("punctuation") or "")
                        ),
                    }
                )
    return {
        "text": "\n".join(texts),
        "duration_s": None if duration_ms is None else float(duration_ms) / 1000.0,
        "segments": segments,
        "words": words,
    }


def _stage_audio(
    source: Path,
    input_dir: Path,
    ffmpeg: Path,
    cfg: dict[str, Any],
) -> Path:
    """Copy a supported file, or transcode browser formats to WAV first."""

    if source.suffix.lower() in _FIRERED_SUPPORTED_EXTENSIONS:
        target = input_dir / f"audio{source.suffix.lower()}"
        shutil.copy2(source, target)
        return target

    audio_cfg = cfg.get("audio") if isinstance(cfg.get("audio"), dict) else {}
    sample_rate = int(audio_cfg.get("target_sample_rate", 16000))
    channels = int(audio_cfg.get("channels", 1))
    target = input_dir / "audio.wav"
    command = [
        str(ffmpeg),
        "-y",
        "-i",
        str(source),
        "-vn",
        "-ar",
        str(sample_rate),
        "-ac",
        str(channels),
        "-acodec",
        "pcm_s16le",
        str(target),
    ]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(audio_cfg.get("convert_timeout_seconds", 300)),
        )
    except subprocess.TimeoutExpired as exc:
        raise AsrExecutionError("音频转码超时") from exc
    except OSError as exc:
        raise AsrExecutionError(f"无法启动 ffmpeg：{exc}") from exc
    if completed.returncode != 0 or not target.is_file():
        detail = (completed.stderr or completed.stdout or "").strip()
        if len(detail) > 1500:
            detail = detail[-1500:]
        raise AsrExecutionError(f"ffmpeg 无法读取上传音频：{detail or '未知错误'}")
    return target


def _read_single_result(result_file: Path, expected_uttid: str) -> dict[str, Any]:
    if not result_file.is_file():
        raise AsrExecutionError(f"FireRedASR2S 未生成结果文件：{result_file}")

    results: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        result_file.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AsrExecutionError(
                f"result.jsonl 第 {line_number} 行不是有效 JSON"
            ) from exc
        if isinstance(item, dict):
            results.append(item)

    if not results:
        raise AsrExecutionError("FireRedASR2S 结果为空")
    matches = [item for item in results if item.get("uttid") == expected_uttid]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise AsrExecutionError(
            f"FireRedASR2S 为 {expected_uttid!r} 返回了重复结果"
        )
    if len(results) == 1 and results[0].get("uttid") is None:
        # Compatibility for a custom CLI that omits uttid entirely.
        return results[0]
    raise AsrExecutionError(
        f"FireRedASR2S 返回 {len(results)} 条结果，但没有匹配 {expected_uttid!r} 的记录"
    )


def _normalise_result(
    payload: dict[str, Any],
    cfg: dict[str, Any],
    artifacts: dict[str, str | None],
) -> dict[str, Any]:
    threshold = float(cfg.get("low_conf_threshold", 0.90))
    tolerance = float(cfg.get("timestamp_tolerance_seconds", 0.02))
    duration_value = payload.get("dur_s", payload.get("duration_s"))
    if duration_value is None:
        duration_value = payload.get("duration")
    duration_s = None if duration_value is None else float(duration_value)
    if duration_s is not None and duration_s < 0:
        raise AsrExecutionError(f"ASR 音频时长无效：{duration_s:g}")

    source_segments = payload.get("sentences")
    if source_segments is None:
        source_segments = payload.get("segments", [])
    if not isinstance(source_segments, list):
        raise AsrExecutionError("ASR 结果中的 sentences/segments 不是数组")

    segments: list[dict[str, Any]] = []
    for index, item in enumerate(source_segments):
        if not isinstance(item, dict):
            raise AsrExecutionError(f"ASR 第 {index + 1} 个分句不是 object")
        start = _seconds(item, "start", "start_ms")
        end = _seconds(item, "end", "end_ms")
        start, end = _bounded_span(
            start,
            end,
            duration_s,
            tolerance,
            f"第 {index + 1} 个分句",
        )
        confidence_value = item.get("conf", item.get("asr_confidence"))
        confidence = (
            None if confidence_value is None else float(confidence_value)
        )
        if confidence is not None and not 0 <= confidence <= 1:
            raise AsrExecutionError(
                f"ASR 第 {index + 1} 个分句置信度无效：{confidence:g}"
            )
        text = str(item.get("text", "")).strip()
        segments.append(
            {
                "start": start,
                "end": end,
                "text": text,
                "conf": confidence,
                # Missing confidence is treated conservatively, not as reliable.
                "low_conf": confidence is None or confidence < threshold,
            }
        )
    segments.sort(key=lambda item: (item["start"], item["end"]))
    if duration_s is None:
        duration_s = max((item["end"] for item in segments), default=0.0)

    source_words = payload.get("words", [])
    words: list[dict[str, Any]] = []
    if isinstance(source_words, list):
        for item in source_words:
            if not isinstance(item, dict):
                continue
            start, end = _bounded_span(
                _seconds(item, "start", "start_ms"),
                _seconds(item, "end", "end_ms"),
                duration_s,
                tolerance,
                "词级时间戳",
            )
            words.append(
                {
                    "start": start,
                    "end": end,
                    "text": str(item.get("text", "")),
                }
            )
    words.sort(key=lambda item: (item["start"], item["end"]))

    source_vad = payload.get("vad_segments_ms", payload.get("vad_segments", []))
    vad_segments: list[list[float]] = []
    if isinstance(source_vad, list):
        for span in source_vad:
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                continue
            divisor = 1000.0 if "vad_segments_ms" in payload else 1.0
            start, end = _bounded_span(
                float(span[0]) / divisor,
                float(span[1]) / divisor,
                duration_s,
                tolerance,
                "VAD 时间戳",
            )
            vad_segments.append([start, end])
    vad_segments.sort(key=lambda item: (item[0], item[1]))

    text = payload.get("text")
    if text is None:
        text = "".join(item["text"] for item in segments)
    return {
        "schema_version": 1,
        "provider": str(cfg.get("provider", "fireredasr2s")),
        "transport": str(cfg.get("transport", "http")),
        "text": str(text),
        "duration_s": duration_s,
        "low_conf_threshold": threshold,
        "segments": segments,
        "words": words,
        "vad_segments": vad_segments,
        "artifacts": artifacts,
    }


def _seconds(item: dict[str, Any], seconds_key: str, milliseconds_key: str) -> float:
    if item.get(seconds_key) is not None:
        return float(item[seconds_key])
    if item.get(milliseconds_key) is not None:
        return float(item[milliseconds_key]) / 1000.0
    raise AsrExecutionError(
        f"ASR 时间字段缺失：需要 {seconds_key} 或 {milliseconds_key}"
    )


def _bounded_span(
    start: float,
    end: float,
    duration_s: float | None,
    tolerance: float,
    label: str,
) -> tuple[float, float]:
    if start < 0 or end < start:
        raise AsrExecutionError(f"ASR {label}时间无效：{start:g}-{end:g}")
    if duration_s is None:
        return start, end
    if start > duration_s + tolerance or end > duration_s + tolerance:
        raise AsrExecutionError(
            f"ASR {label}越过音频结尾：{start:g}-{end:g} > {duration_s:g}"
        )
    return min(start, duration_s), min(end, duration_s)


def _required_file(config: dict[str, Any], key: str) -> Path:
    value = config.get(key)
    path = Path(os.path.expandvars(str(value))).resolve() if value else None
    if path is None or not path.is_file():
        raise AsrConfigError(f"asr.yaml 的 local_cli.{key} 文件不存在：{value}")
    return path


def _required_dir(config: dict[str, Any], key: str) -> Path:
    value = config.get(key)
    path = Path(os.path.expandvars(str(value))).resolve() if value else None
    if path is None or not path.is_dir():
        raise AsrConfigError(f"asr.yaml 的 local_cli.{key} 目录不存在：{value}")
    return path


def _required_artifact(directory: Path, filename: str, label: str) -> Path:
    path = directory / filename
    if not path.is_file():
        raise AsrExecutionError(f"FireRedASR2S 未生成 {label}：{path}")
    return path
