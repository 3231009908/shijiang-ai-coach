"""OpenAI-compatible JSON client used by the evaluation stages.

The client deliberately keeps provider-specific details behind one small
adapter.  Nothing in this module logs request headers or the configured API
key.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping
from typing import Any

import httpx

from ..config.settings import load_llm_config


class LLMConfigurationError(RuntimeError):
    """The local LLM configuration is missing or incomplete."""


class LLMRequestError(RuntimeError):
    """The provider rejected a request or returned an unusable response."""


_PLACEHOLDERS = {
    "",
    "replace-with-your-api-key",
    "replace-with-judge-model",
    "replace-with-segmenter-model",
    "replace-with-report-model",
}


def _configured_api_key(config: Mapping[str, Any]) -> str:
    """Resolve an API key without mutating or logging its source."""

    value = str(config.get("api_key") or "").strip()
    env_name = str(config.get("api_key_env") or "").strip()
    if (not value or value in _PLACEHOLDERS) and env_name:
        value = os.getenv(env_name, "").strip()
    return value


def _provider_configs(config: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return enabled providers in routing order, including legacy configs."""

    providers = config.get("providers")
    if not isinstance(providers, Mapping):
        return [(str(config.get("provider") or "default"), dict(config))]

    routing = config.get("routing")
    requested_order = (
        routing.get("order")
        if isinstance(routing, Mapping)
        else None
    )
    if requested_order is None:
        order = list(providers)
    elif isinstance(requested_order, list):
        order = [str(item) for item in requested_order]
    else:
        raise LLMConfigurationError("LLM routing.order 必须是数组")

    result: list[tuple[str, dict[str, Any]]] = []
    for name in order:
        provider = providers.get(name)
        if not isinstance(provider, Mapping):
            raise LLMConfigurationError(f"LLM 后端 {name} 不存在或不是对象")
        if provider.get("enabled", True) is False:
            continue
        merged = {
            key: value
            for key, value in config.items()
            if key not in {"providers", "routing"}
        }
        merged.update(provider)
        result.append((name, merged))
    return result


def _validate_provider(name: str, config: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    if not str(config.get("base_url") or "").strip():
        missing.append(f"{name}.base_url")
    api_key = _configured_api_key(config)
    if config.get("requires_api_key", True) and api_key in _PLACEHOLDERS:
        missing.append(f"{name}.api_key/api_key_env")
    models = config.get("models")
    if not isinstance(models, Mapping):
        missing.append(f"{name}.models")
    else:
        for role in ("segmenter", "judge", "report"):
            if str(models.get(role) or "").strip() in _PLACEHOLDERS:
                missing.append(f"{name}.models.{role}")
    return missing


def validate_llm_config(config: Mapping[str, Any]) -> None:
    """Validate enabled providers without ever echoing secret values."""

    providers = _provider_configs(config)
    if not providers:
        raise LLMConfigurationError("LLM 配置没有启用任何后端")
    missing: list[str] = []
    for name, provider in providers:
        missing.extend(_validate_provider(name, provider))
    if missing:
        raise LLMConfigurationError(
            "LLM 配置缺少有效字段：" + "、".join(missing)
        )


def _extract_json(content: Any) -> dict[str, Any]:
    """Parse a JSON object from plain text or a fenced model response."""

    if isinstance(content, Mapping):
        return dict(content)
    if isinstance(content, list):
        # Some OpenAI-compatible providers return typed content blocks.
        content = "".join(
            str(item.get("text", ""))
            for item in content
            if isinstance(item, Mapping)
        )
    if not isinstance(content, str):
        raise LLMRequestError("模型响应中没有可解析的文本内容")

    candidate = content.strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*(.*?)\s*```", candidate, flags=re.IGNORECASE | re.DOTALL
    )
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start < 0 or end <= start:
            raise LLMRequestError("模型没有返回 JSON 对象") from None
        try:
            parsed = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMRequestError(
                f"模型返回的 JSON 无法解析（第 {exc.lineno} 行第 {exc.colno} 列）"
            ) from None
    if not isinstance(parsed, dict):
        raise LLMRequestError("模型响应必须是单个 JSON 对象")
    return parsed


class LLMClient:
    """Minimal synchronous client for ``/chat/completions`` JSON calls."""

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = dict(config or load_llm_config())
        validate_llm_config(self.config)
        self._providers = _provider_configs(self.config)
        self._transport = transport

    def complete_json(
        self,
        role: str,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
    ) -> dict[str, Any]:
        last_error: LLMRequestError | None = None
        for _, provider in self._providers:
            try:
                return self._complete_with_provider(
                    provider,
                    role=role,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                )
            except LLMRequestError as exc:
                last_error = exc
        if last_error is None:
            raise LLMConfigurationError("LLM 配置没有可调用的后端")
        if len(self._providers) == 1:
            raise last_error
        names = "、".join(name for name, _ in self._providers)
        raise LLMRequestError(f"所有已启用的模型后端均失败（{names}）") from last_error

    def _complete_with_provider(
        self,
        config: Mapping[str, Any],
        *,
        role: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
    ) -> dict[str, Any]:
        models = config["models"]
        if role not in models:
            raise LLMConfigurationError(f"未配置 models.{role}")

        base_url = str(config["base_url"]).rstrip("/")
        timeout_s = float(config.get("timeout_s", 120))
        request_retries = max(0, min(int(config.get("request_retries", 2)), 5))
        payload = {
            "model": models[role],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "stream": False,
        }
        if config.get("json_mode", True):
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        api_key = _configured_api_key(config)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        response: httpx.Response | None = None
        last_transport_error: httpx.HTTPError | None = None
        with httpx.Client(
            timeout=timeout_s,
            transport=self._transport,
            trust_env=False,
        ) as client:
            for attempt in range(request_retries + 1):
                try:
                    response = client.post(
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    last_transport_error = None
                except httpx.HTTPError as exc:
                    last_transport_error = exc
                    if attempt >= request_retries:
                        break
                    time.sleep(min(2**attempt, 4))
                    continue
                if not response.is_error:
                    break
                retryable = response.status_code == 429 or response.status_code >= 500
                if not retryable or attempt >= request_retries:
                    break
                retry_after = response.headers.get("retry-after")
                try:
                    delay = min(max(float(retry_after), 0), 10)
                except (TypeError, ValueError):
                    delay = min(2**attempt, 4)
                time.sleep(delay)

        if last_transport_error is not None:
            if isinstance(last_transport_error, httpx.TimeoutException):
                raise LLMRequestError(
                    f"模型请求超时（{timeout_s:g} 秒）"
                ) from last_transport_error
            raise LLMRequestError("无法连接模型 API") from last_transport_error
        if response is None:
            raise LLMRequestError("模型 API 未返回响应")
        if response.is_error:
            detail = response.text.strip().replace("\n", " ")[:300]
            suffix = f"：{detail}" if detail else ""
            raise LLMRequestError(
                f"模型 API 返回 HTTP {response.status_code}{suffix}"
            )
        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMRequestError("模型 API 响应结构不符合预期") from exc
        return _extract_json(content)
