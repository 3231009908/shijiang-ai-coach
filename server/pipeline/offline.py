"""Offline M2-a runner for existing timestamped transcripts.

Example:
    python -m server.pipeline.offline ^
      --transcript deliver/transcripts/S-069_第一次试讲练习.txt ^
      --topic 毫米的认识
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import uuid
from pathlib import Path

from ..config.settings import DATA_DIR
from .stages import parse_timestamped_transcript, run_analysis_pipeline


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", value, flags=re.UNICODE)
    return cleaned.strip("_")[:60] or "offline"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="离线转写 → segmenter → 多裁判 → report"
    )
    parser.add_argument("--transcript", required=True, help="带时间戳的 txt 转写")
    parser.add_argument("--topic", required=True, help="本次试讲课题")
    parser.add_argument("--topic-id", default=None)
    parser.add_argument("--session-id", default=None)
    parser.add_argument(
        "--user-events",
        default=None,
        help="可选 user_events JSON 文件",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="产物目录；默认 data/offline_runs/<时间-文件名>",
    )
    args = parser.parse_args()

    source = Path(args.transcript)
    session_id = args.session_id or f"offline-{uuid.uuid4().hex[:8]}"
    if args.output:
        output_dir = Path(args.output)
    else:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        output_dir = (
            DATA_DIR
            / "offline_runs"
            / f"{stamp}-{_safe_name(source.stem)}"
        )
    user_events = []
    if args.user_events:
        user_events = json.loads(
            Path(args.user_events).read_text(encoding="utf-8")
        )
        if not isinstance(user_events, list):
            raise ValueError("user_events 文件必须是 JSON 数组")

    transcript = parse_timestamped_transcript(source)

    def progress(action: str, stage: str) -> None:
        labels = {"start": "开始", "done": "完成"}
        print(f"[{labels[action]}] {stage}", flush=True)

    result = run_analysis_pipeline(
        session_id=session_id,
        topic=args.topic,
        topic_id=args.topic_id,
        transcript=transcript,
        output_dir=output_dir,
        user_events=user_events,
        stage_event=progress,
    )
    print(
        json.dumps(
            {
                "session_id": session_id,
                "report_id": result["report_id"],
                "score_status": result["score_status"],
                "ref_score": result["ref_score"],
                "ref_band": result["ref_band"],
                "report_fallback_used": result["report_fallback_used"],
                "output_dir": str(output_dir.resolve()),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
