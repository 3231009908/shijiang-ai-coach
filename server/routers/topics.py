"""题库与抽题。

本机可使用 data/topics/primary_math_topics.json；公开仓库首次运行时自动使用
examples/topics.sample.json，因此真实题库无需进入 Git。
"""
import json
import random

from fastapi import APIRouter, HTTPException

from ..config.settings import DATA_DIR, EXAMPLES_DIR

router = APIRouter(tags=["topics"])
_TOPICS_PATH = DATA_DIR / "topics" / "primary_math_topics.json"
_SAMPLE_TOPICS_PATH = EXAMPLES_DIR / "topics.sample.json"


def _load() -> dict:
    source = _TOPICS_PATH if _TOPICS_PATH.is_file() else _SAMPLE_TOPICS_PATH
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("topics"), list):
        raise RuntimeError("topic bank must contain a topics array")
    requirements = payload.get("default_requirements", [])
    if not isinstance(requirements, list) or not all(
        isinstance(item, str) for item in requirements
    ):
        raise RuntimeError("topic bank default_requirements must be a string array")
    payload["default_requirements"] = requirements
    return payload


@router.get("/topics")
def list_topics():
    """Return the complete topic-bank contract used by the mock client."""

    return _load()


@router.get("/topics/draw")
def draw_topic():
    payload = _load()
    if not payload["topics"]:
        raise HTTPException(status_code=503, detail="topic bank is empty")
    return {
        "topic": random.choice(payload["topics"]),
        "default_requirements": payload["default_requirements"],
        # Backward-compatible alias used by the current draw page.
        "requirements": payload["default_requirements"],
    }
