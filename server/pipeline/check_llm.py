"""Minimal, data-free LLM configuration smoke check."""

from __future__ import annotations

import argparse
import json

from .llm_client import LLMClient


def main() -> None:
    parser = argparse.ArgumentParser(description="检查模型 API 配置与 JSON 输出")
    parser.add_argument(
        "--role",
        choices=("segmenter", "judge", "report"),
        default="segmenter",
    )
    args = parser.parse_args()
    client = LLMClient()
    result = client.complete_json(
        args.role,
        system_prompt="你是 API 连通性检查器，只返回 JSON 对象。",
        user_prompt='不要处理任何用户数据。只返回 {"ok": true}。',
        temperature=0,
    )
    print(
        json.dumps(
            {
                "ok": result.get("ok") is True,
                "role": args.role,
                "json_response": isinstance(result, dict),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
