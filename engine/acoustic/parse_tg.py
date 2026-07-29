#!/usr/bin/env python3
"""Parse FireRedASR TextGrid output and calculate deterministic audio metrics."""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

FILLERS = [
    "那么",
    "然后",
    "就是",
    "这个",
    "那个",
    "对不对",
    "是不是",
    "嗯",
    "啊",
    "呃",
    "好的",
    "哦",
]
PAUSE_VLONG_S = 3.0
CONF_SUSPECT = 0.90
CTX_GAP_S = 20.0


def parse_textgrid(path: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], float]:
    """Return sentence intervals and total duration from a TextGrid file."""

    content = Path(path).read_text(encoding="utf-8")
    match = re.search(r"item \[1\]:(.*?)item \[2\]:", content, re.S)
    body = match.group(1) if match else content
    pattern = re.compile(
        r'intervals \[\d+\]:\s*xmin = ([\d.]+)\s*'
        r'xmax = ([\d.]+)\s*text = "(.*?)"',
        re.S,
    )
    segments: list[dict[str, Any]] = []
    for interval in pattern.finditer(body):
        start = float(interval.group(1))
        end = float(interval.group(2))
        text = interval.group(3).strip()
        confidence = None
        if text:
            parts = text.rsplit("\n", 1)
            if len(parts) == 2 and re.fullmatch(r"[\d.]+", parts[1].strip()):
                text = parts[0].strip()
                confidence = float(parts[1])
        segments.append(
            {"t0": start, "t1": end, "text": text, "conf": confidence}
        )

    if not segments:
        raise ValueError(f"未解析到任何 interval: {path}")
    return segments, max(segment["t1"] for segment in segments)


def analyze(
    path: str | os.PathLike[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Calculate the B-layer acoustic metrics for one TextGrid file."""

    segments, total = parse_textgrid(path)
    speech = [segment for segment in segments if segment["text"]]
    silences = [segment for segment in segments if not segment["text"]]
    full_text = "".join(segment["text"] for segment in speech)
    chinese_characters = len(re.sub(r"[^\u4e00-\u9fff]", "", full_text))
    latin_words = len(re.findall(r"[A-Za-z]+", full_text))
    language = "zh" if chinese_characters >= latin_words else "non-zh"
    cpm_valid = language == "zh"
    speech_duration = sum(segment["t1"] - segment["t0"] for segment in speech)

    # IntervalTier does not guarantee empty intervals at both boundaries.
    epsilon = 1e-6
    inner_silences = [
        segment
        for segment in silences
        if segment["t0"] > epsilon and segment["t1"] < total - epsilon
    ]
    very_long_pauses = [
        segment
        for segment in inner_silences
        if segment["t1"] - segment["t0"] >= PAUSE_VLONG_S
    ]
    low_confidence = [
        segment
        for segment in speech
        if segment["conf"] is not None and segment["conf"] < CONF_SUSPECT
    ]
    filler_counts = {
        word: full_text.count(word)
        for word in FILLERS
        if full_text.count(word) > 0
    }

    silence_context: list[dict[str, Any]] = []
    previous_speech = None
    for segment in segments:
        if not segment["text"]:
            continue
        if (
            previous_speech is not None
            and segment["t0"] - previous_speech["t1"] >= CTX_GAP_S
        ):
            silence_context.append(
                {
                    "gap_s": round(segment["t0"] - previous_speech["t1"], 1),
                    "at": round(previous_speech["t1"], 1),
                    "before": previous_speech["text"][-30:],
                    "after": segment["text"][:30],
                }
            )
        previous_speech = segment

    characters_per_minute = (
        round(chinese_characters / (speech_duration / 60))
        if speech_duration
        else 0
    )
    statistics = {
        "file": Path(path).name,
        "total_min": round(total / 60, 1),
        "speech_ratio": round(speech_duration / total, 2),
        "chars": chinese_characters,
        "cpm": characters_per_minute,
        "lang": language,
        "cpm_valid": cpm_valid,
        "latin_words": latin_words,
        "long_pause_3s_n": len(very_long_pauses),
        "max_pause_s": round(
            max(
                (
                    segment["t1"] - segment["t0"]
                    for segment in inner_silences
                ),
                default=0,
            ),
            1,
        ),
        "low_conf_n": len(low_confidence),
        "fillers_top5": dict(
            sorted(filler_counts.items(), key=lambda item: -item[1])[:5]
        ),
        "long_silence_context": silence_context,
        "fingerprint": (
            f"{round(total / 60, 1)}|"
            f"{round(speech_duration / total, 2)}|"
            f"{characters_per_minute}|"
            f"{len(very_long_pauses)}|"
            f"{len(low_confidence)}"
        ),
    }
    return statistics, segments


def dump_transcript(
    segments: list[dict[str, Any]],
    output_path: str | os.PathLike[str],
) -> None:
    """Write a timestamped transcript and flag low-confidence speech."""

    with Path(output_path).open("w", encoding="utf-8") as output:
        for segment in segments:
            if not segment["text"]:
                continue
            suspect = (
                " [存疑]"
                if segment["conf"] is not None
                and segment["conf"] < CONF_SUSPECT
                else ""
            )
            output.write(
                f"[{segment['t0']:.1f}-{segment['t1']:.1f}]"
                f"{suspect} {segment['text']}\n"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="TextGrid → 声学指标、转写与查重")
    parser.add_argument("path", help="TextGrid 文件或目录")
    parser.add_argument("--out", default="./out", help="输出目录")
    parser.add_argument("--registry", default=None, help="已入档指纹表 JSON")
    args = parser.parse_args()

    output_dir = Path(args.out)
    output_dir.mkdir(parents=True, exist_ok=True)
    registry = {}
    if args.registry and Path(args.registry).exists():
        registry = json.loads(Path(args.registry).read_text(encoding="utf-8"))
    files = (
        sorted(glob.glob(os.path.join(args.path, "*.TextGrid")))
        if os.path.isdir(args.path)
        else [args.path]
    )

    results = []
    for path in files:
        try:
            statistics, segments = analyze(path)
        except (OSError, ValueError) as error:
            print(
                f"[损坏/跳过] {Path(path).name[:40]} -> {error}",
                file=sys.stderr,
            )
            continue
        duplicates = [
            sample_id
            for sample_id, fingerprint in registry.items()
            if fingerprint == statistics["fingerprint"]
        ]
        statistics["dup_of"] = duplicates[0] if duplicates else None
        results.append(statistics)
        safe_name = re.sub(r"[^\w]", "", Path(path).name)[:20]
        dump_transcript(segments, output_dir / f"{safe_name}.txt")

    (output_dir / "blayer_stats.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(json.dumps(results, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
