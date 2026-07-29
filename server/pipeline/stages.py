"""Real post-ASR evaluation stages.

Each stage is independently callable and every artifact is persisted by
``run_analysis_pipeline``.  The same runner powers the offline M2-a CLI and
the web server, so prompt/schema behaviour cannot silently diverge.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import uuid
from copy import deepcopy
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from engine.report.validators import validate_report

from ..config.settings import load_llm_config
from .llm_client import LLMClient


ROOT = Path(__file__).resolve().parent.parent.parent
SCHEMA_DIR = ROOT / "engine" / "schemas"
PROMPT_DIR = ROOT / "engine" / "judge" / "prompts"
DIMENSIONS = ("A1", "A2", "A3", "A4", "A5")
DIMENSION_WEIGHTS = {"A1": 20, "A2": 25, "A3": 20, "A4": 20, "A5": 15}
DIMENSION_TITLES = {
    "A1": "教学目标与结构——这堂课的骨架",
    "A2": "知识讲解——讲得对不对",
    "A3": "课堂互动——学生在你的课里吗",
    "A4": "语言表达——说得清不清楚",
    "A5": "收尾与作业——这堂课怎么结束的",
}
# 未覆盖维度的固定文案。schema 要求 one_line ≥12 字，短于此会让部分评分报告直接被打回。
UNCOVERED_ONE_LINE = "本片段未覆盖此环节，不计分也不做缺失惩罚。"
METRIC_LABELS = {
    "duration": "试讲时长",
    "speech_ratio": "发声占比",
    "cpm": "表达语速",
    "long_pause": "长停顿",
    "max_silence": "最长静默",
    "filler": "高频口头禅",
}
DIMENSION_RECIPES = {
    "A1": {
        "why": "清楚的环节边界能让考官快速看见你的教学设计。",
        "how": "把导入、新授、巩固、小结各压成一句过渡语，再按顺序连起来。",
        "drill": "只录一遍四句过渡语，逐句检查是否说清“现在做什么、为什么转段”。",
    },
    "A2": {
        "why": "核心概念与推导是试讲中权重最高、也最需要证据支撑的部分。",
        "how": "把核心结论拆成“条件—过程—结论”三句，并用一道例题当场核对。",
        "drill": "遮住讲稿讲一遍三句话，再对照教材逐项核验公式、单位和结论。",
    },
    "A3": {
        "why": "提问后的承接动作决定互动是在推动课堂，还是停留在形式上。",
        "how": "每个核心问题都走“停两秒—复述学生要点—追问理由”三步。",
        "drill": "选三个核心问题各走一遍三步法，回听时给每一步打勾。",
    },
    "A4": {
        "why": "简洁、完整的句子能让考官把精力放在你的教学思路上。",
        "how": "把最长的一句拆成两句：先说结论，再补理由或例子。",
        "drill": "截取这一处连续讲三遍，每遍只保留一个结论和一个理由。",
    },
    "A5": {
        "why": "小结与作业是考官确认课堂闭环的最后证据。",
        "how": "作业一次说全四项：学习动作、对象、产出、检查方式。",
        "drill": "用二十秒口播一条四项齐全的作业指令，录完逐项核对。",
    },
}
FILLERS = (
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
)
STAGE_REFERENCE_RANGES = {
    "开场": [0.0, 0.05],
    "导入": [0.08, 0.15],
    "新授": [0.45, 0.60],
    "巩固": [0.15, 0.25],
    "小结收尾": [0.05, 0.12],
}
TRANSCRIPT_LINE = re.compile(
    r"^\[(?P<start>\d+(?:\.\d+)?)-(?P<end>\d+(?:\.\d+)?)\]\s*"
    r"(?P<suspect>\[存疑\]\s*)?(?P<text>.*\S)\s*$"
)


class StageValidationError(RuntimeError):
    """An LLM stage exhausted its schema-validation retries."""


def _schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def _schema_errors(payload: Mapping[str, Any], schema_name: str) -> list[str]:
    try:
        import jsonschema
    except ImportError as exc:
        raise RuntimeError(
            "缺少 jsonschema；请先安装 server/requirements.txt"
        ) from exc
    schema = deepcopy(_schema(schema_name))
    # Keep validation self-contained on Windows; the judge-input schema's
    # relative file ref is expanded instead of being fetched as a URI.
    if schema_name == "judge_input.schema.json":
        schema["properties"]["stage_segments"] = deepcopy(
            _schema("stage_segmentation.schema.json")["properties"]["segments"]
        )
    validator = jsonschema.Draft7Validator(schema)
    return [
        f"{'/'.join(str(part) for part in error.absolute_path) or '$'}: "
        f"{error.message}"
        for error in validator.iter_errors(payload)
    ]


def _write_json(path: Path, payload: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return str(path)


def parse_timestamped_transcript(path: str | Path) -> dict[str, Any]:
    """Read ``deliver/transcripts/*.txt`` into the standard ASR structure."""

    source = Path(path)
    segments: list[dict[str, Any]] = []
    for line_number, raw in enumerate(
        source.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.strip()
        if not line:
            continue
        match = TRANSCRIPT_LINE.match(line)
        if not match:
            raise ValueError(f"转写第 {line_number} 行格式无效")
        start = float(match.group("start"))
        end = float(match.group("end"))
        if start < 0 or end <= start:
            raise ValueError(f"转写第 {line_number} 行时间范围无效")
        segments.append(
            {
                "start": start,
                "end": end,
                "text": match.group("text").strip(),
                "conf": None,
                "low_conf": bool(match.group("suspect")),
            }
        )
    if not segments:
        raise ValueError("转写文件中没有有效句段")
    segments.sort(key=lambda item: (item["start"], item["end"]))
    duration_s = max(item["end"] for item in segments)
    return {
        "duration_s": duration_s,
        "text": "".join(item["text"] for item in segments),
        "segments": segments,
        "vad_segments": [
            [item["start"], item["end"]] for item in segments
        ],
        "words": [],
        "artifacts": {"source_transcript": str(source.resolve())},
    }


def _normalise_transcript(transcript: Mapping[str, Any]) -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    for index, raw in enumerate(transcript.get("segments") or []):
        start = float(raw.get("start", 0))
        end = float(raw.get("end", 0))
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        if start < 0 or end <= start:
            raise ValueError(f"transcript.segments[{index}] 时间范围无效")
        segments.append(
            {
                "start": start,
                "end": end,
                "text": text,
                "conf": raw.get("conf"),
                "low_conf": bool(raw.get("low_conf", raw.get("conf") is None)),
            }
        )
    if not segments:
        raise ValueError("transcript.segments 不能为空")
    segments.sort(key=lambda item: (item["start"], item["end"]))
    duration_s = float(
        transcript.get("duration_s") or max(item["end"] for item in segments)
    )
    if duration_s + 0.01 < max(item["end"] for item in segments):
        raise ValueError("transcript.duration_s 小于句段结束时间")
    return {
        **dict(transcript),
        "duration_s": duration_s,
        "text": str(transcript.get("text") or "".join(s["text"] for s in segments)),
        "segments": segments,
    }


def _merge_spans(spans: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(item[0], item[1]) for item in merged]


def _overlaps(start: float, end: float, spans: Iterable[tuple[float, float]]) -> bool:
    return any(max(start, left) < min(end, right) for left, right in spans)


def analyze_transcript(
    transcript: Mapping[str, Any],
    *,
    stage_segments: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute B-layer metrics with optional exclusion of ``其他`` spans."""

    normalised = _normalise_transcript(transcript)
    duration_s = normalised["duration_s"]
    excluded = _merge_spans(
        (
            (max(0.0, float(item["start"])), min(duration_s, float(item["end"])))
            for item in (stage_segments or [])
            if item.get("stage") == "其他"
        )
    )
    included = [
        item
        for item in normalised["segments"]
        if not _overlaps(item["start"], item["end"], excluded)
    ]
    speech_spans = _merge_spans((item["start"], item["end"]) for item in included)
    speech_s = sum(end - start for start, end in speech_spans)
    excluded_s = sum(end - start for start, end in excluded)
    effective_s = max(duration_s - excluded_s, 0.001)
    full_text = "".join(item["text"] for item in included)
    chinese_chars = len(re.findall(r"[\u4e00-\u9fff]", full_text))
    latin_words = len(re.findall(r"[A-Za-z]+", full_text))
    lang = "zh" if chinese_chars >= latin_words else "non-zh"
    cpm_valid = lang == "zh" and speech_s > 0
    cpm = round(chinese_chars / (speech_s / 60)) if cpm_valid else 0

    gaps: list[dict[str, float]] = []
    for (_, previous_end), (next_start, _) in zip(
        speech_spans, speech_spans[1:]
    ):
        if next_start <= previous_end:
            continue
        if _overlaps(previous_end, next_start, excluded):
            continue
        gaps.append(
            {
                "start": round(previous_end, 3),
                "end": round(next_start, 3),
            }
        )
    long_pauses = [
        gap for gap in gaps if gap["end"] - gap["start"] >= 3.0
    ]
    filler_counts = sorted(
        (
            [word, full_text.count(word)]
            for word in FILLERS
            if full_text.count(word)
        ),
        key=lambda pair: (-pair[1], pair[0]),
    )[:5]
    return {
        "total_min": round(effective_s / 60, 2),
        "speech_ratio": round(min(speech_s / effective_s, 1.0), 3),
        "chars": chinese_chars,
        "cpm": cpm,
        "lang": lang,
        "cpm_valid": cpm_valid,
        "latin_words": latin_words,
        "long_pause_3s_n": len(long_pauses),
        "max_silence_s": round(
            max((gap["end"] - gap["start"] for gap in gaps), default=0.0), 1
        ),
        "low_conf_n": sum(bool(item["low_conf"]) for item in included),
        "filler_top5": filler_counts,
        "pause_spans": long_pauses,
        "excluded_other_spans": [
            {"start": start, "end": end} for start, end in excluded
        ],
    }


def _validated_completion(
    client: Any,
    role: str,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    schema_name: str,
    retries: int,
    semantic_validator: Callable[[Mapping[str, Any]], list[str]] | None = None,
) -> dict[str, Any]:
    feedback = ""
    last_errors: list[str] = []
    for _ in range(retries + 1):
        payload = client.complete_json(
            role,
            system_prompt=system_prompt,
            user_prompt=user_prompt + feedback,
            temperature=temperature,
        )
        errors = _schema_errors(payload, schema_name)
        if semantic_validator:
            errors.extend(semantic_validator(payload))
        if not errors:
            return payload
        last_errors = errors
        feedback = (
            "\n\n上一次输出未通过校验。请只返回修正后的完整 JSON 对象。"
            "\n违规项：\n- "
            + "\n- ".join(errors[:12])
        )
    raise StageValidationError(
        f"{role} 连续 {retries + 1} 次未通过校验："
        + "；".join(last_errors[:5])
    )


def segment_transcript(
    transcript: Mapping[str, Any],
    client: Any,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    normalised = _normalise_transcript(transcript)
    schema = _schema("stage_segmentation.schema.json")
    system_prompt = (PROMPT_DIR / "segmenter.md").read_text(encoding="utf-8")
    system_prompt += (
        "\n\n以下是必须遵守的输出 JSON Schema：\n"
        + json.dumps(schema, ensure_ascii=False)
    )
    user_payload = {
        "duration_s": normalised["duration_s"],
        "segments": [
            {
                "start": item["start"],
                "end": item["end"],
                "text": item["text"],
                "low_conf": item["low_conf"],
            }
            for item in normalised["segments"]
        ],
    }

    def semantic(payload: Mapping[str, Any]) -> list[str]:
        errors: list[str] = []
        previous_end = -math.inf
        duration_s = normalised["duration_s"]
        for index, item in enumerate(payload.get("segments") or []):
            start, end = float(item["start"]), float(item["end"])
            if start < 0 or end <= start:
                errors.append(f"segments[{index}] 时间范围无效")
            if end > duration_s + 0.5:
                errors.append(f"segments[{index}] 超出总时长")
            if start < previous_end - 0.01:
                errors.append(f"segments[{index}] 与前一环节重叠或乱序")
            previous_end = end
        if not payload.get("segments"):
            errors.append("segments 不能为空")
        return errors

    segmenter_config = config.get("segmenter") or {}
    result = _validated_completion(
        client,
        "segmenter",
        system_prompt=system_prompt,
        user_prompt=(
            "请切分下面的带时间戳试讲，只返回 JSON：\n"
            + json.dumps(user_payload, ensure_ascii=False)
        ),
        temperature=float(segmenter_config.get("temperature", 0.1)),
        schema_name="stage_segmentation.schema.json",
        retries=int(
            segmenter_config.get(
                "max_retries", (config.get("judge") or {}).get("max_retries", 2)
            )
        ),
        semantic_validator=semantic,
    )
    # Assign inter-sentence silence to the preceding stage so downstream
    # ratios use one continuous, non-overlapping timeline.
    result["segments"][0]["start"] = 0.0
    for current, following in zip(
        result["segments"], result["segments"][1:]
    ):
        current["end"] = float(following["start"])
    result["segments"][-1]["end"] = normalised["duration_s"]
    if "fragment_detected" not in result:
        result["fragment_detected"] = not any(
            item["stage"] == "开场" for item in result["segments"]
        )
    return result


def build_judge_input(
    *,
    session_id: str,
    topic: str,
    topic_id: str | None,
    transcript: Mapping[str, Any],
    blayer: Mapping[str, Any],
    segmentation: Mapping[str, Any],
    user_events: Iterable[Mapping[str, Any]] | None = None,
    reference: Mapping[str, Any] | None = None,
    fragment_mode: bool | None = None,
) -> dict[str, Any]:
    normalised = _normalise_transcript(transcript)
    detected = bool(segmentation.get("fragment_detected"))
    short_fragment = normalised["duration_s"] < 120
    return {
        "schema_version": "1.0",
        "rubric_version": "v2-2026-07-23",
        "session": {
            "id": session_id,
            "topic": topic,
            "topic_id": topic_id,
            "duration_min": round(normalised["duration_s"] / 60, 2),
            "fragment_mode": (
                bool(fragment_mode)
                if fragment_mode is not None
                else detected or short_fragment
            ),
        },
        "transcript": [
            {
                "start": item["start"],
                "end": item["end"],
                "text": item["text"],
                "low_conf": item["low_conf"],
            }
            for item in normalised["segments"]
        ],
        "blayer": dict(blayer),
        "stage_segments": list(segmentation.get("segments") or []),
        "user_events": list(user_events or []),
        "reference": dict(reference) if reference else None,
    }


def _render_judge_user(judge_input: Mapping[str, Any]) -> str:
    template = (PROMPT_DIR / "judge_user_template.md").read_text(encoding="utf-8")
    session = judge_input["session"]
    blayer = judge_input["blayer"]
    replacements = {
        "{{topic}}": str(session["topic"]),
        "{{duration_min}}": str(session["duration_min"]),
        "{{fragment_mode}}": str(session["fragment_mode"]).lower(),
        "{{stage_segments_table}}": "\n".join(
            f"- {item['stage']}: {item['start']:.1f}–{item['end']:.1f}s"
            + (f"（{item['note']}）" if item.get("note") else "")
            for item in judge_input["stage_segments"]
        )
        or "（未切出环节）",
        "{{speech_ratio}}": str(blayer["speech_ratio"]),
        "{{cpm}}": str(blayer["cpm"]),
        "{{cpm_valid}}": str(blayer["cpm_valid"]).lower(),
        "{{long_pause_3s_n}}": str(blayer["long_pause_3s_n"]),
        "{{max_silence_s}}": str(blayer.get("max_silence_s", 0)),
        "{{low_conf_n}}": str(blayer["low_conf_n"]),
        "{{filler_lines}}": "、".join(
            f"“{word}”{count}次" for word, count in blayer.get("filler_top5") or []
        )
        or "（无）",
        "{{user_events_lines}}": "\n".join(
            "- " + json.dumps(item, ensure_ascii=False)
            for item in judge_input.get("user_events") or []
        )
        or "（无）",
        "{{knowledge_points_lines}}": "\n".join(
            f"- [{'核心' if item.get('core') else '补充'}] {item['text']}"
            for item in (judge_input.get("reference") or {}).get(
                "knowledge_points", []
            )
        )
        or "（无）",
        "{{transcript_lines}}": "\n".join(
            f"[{item['start']:.1f}-{item['end']:.1f}] "
            + ("〔存疑〕" if item["low_conf"] else "")
            + item["text"]
            for item in judge_input["transcript"]
        ),
    }
    for token, value in replacements.items():
        template = template.replace(token, value)
    return template


def aggregate_judges(judges: list[Mapping[str, Any]]) -> dict[str, Any]:
    if not judges:
        raise ValueError("至少需要一份裁判输出")
    scores: dict[str, float | None] = {}
    applicability: dict[str, str] = {}
    evidence: dict[str, list[dict[str, Any]]] = {}
    for dim in DIMENSIONS:
        candidates = [
            (index, float(item["A_scores"][dim]))
            for index, item in enumerate(judges)
            if item["A_scores"].get(dim) is not None
        ]
        if not candidates:
            scores[dim] = None
            applicability[dim] = "未观察"
            evidence[dim] = []
            continue
        median = statistics.median(value for _, value in candidates)
        median = round(median * 2) / 2
        chosen_index, _ = min(
            candidates, key=lambda pair: (abs(pair[1] - median), pair[0])
        )
        scores[dim] = median
        applicability[dim] = "可观察"
        evidence[dim] = list(judges[chosen_index]["evidence"].get(dim) or [])

    observable = sum(value is not None for value in scores.values())
    if observable == len(DIMENSIONS):
        score_status = "完整评分"
    elif observable:
        score_status = "部分评分"
    else:
        score_status = "不适用"

    def unique_items(field: str, keys: tuple[str, ...]) -> list[dict[str, Any]]:
        seen: set[tuple[Any, ...]] = set()
        merged: list[dict[str, Any]] = []
        for judge in judges:
            for item in judge.get(field) or []:
                identity = tuple(item.get(key) for key in keys)
                if identity in seen:
                    continue
                seen.add(identity)
                merged.append(dict(item))
        return merged

    stage_quality: list[dict[str, Any]] = []
    seen_stages: set[str] = set()
    for judge in judges:
        for item in judge.get("stage_quality") or []:
            if item["stage"] not in seen_stages:
                seen_stages.add(item["stage"])
                stage_quality.append(dict(item))

    confidence_order = {"低": 0, "中": 1, "高": 2}
    confidence = min(
        (str(item.get("confidence", "低")) for item in judges),
        key=lambda value: confidence_order.get(value, 0),
    )
    return {
        "schema_version": "1.0",
        "score_status": score_status,
        "A_scores": scores,
        "applicability": applicability,
        "evidence": evidence,
        "error_patterns": unique_items(
            "error_patterns", ("pattern", "quote", "t_start")
        ),
        "knowledge_flags": unique_items(
            "knowledge_flags", ("quote", "issue", "severity")
        ),
        "stage_quality": stage_quality,
        "confidence": confidence,
    }


def load_judge_system_prompt() -> str:
    """量规 + 校准锚。锚点缺失时评分会系统性虚高，因此明确报错而不是静默降级。"""

    prompt = (PROMPT_DIR / "judge_system.md").read_text(encoding="utf-8")
    anchors = PROMPT_DIR / "judge_anchors.md"
    if not anchors.is_file():
        raise RuntimeError(
            f"缺少校准锚 {anchors}；没有它 judge 会失去评分尺度，"
            "请先跑 deliver/scripts/build_judge_anchors.py"
        )
    return prompt + "\n\n---\n\n" + anchors.read_text(encoding="utf-8")


def judge_transcript(
    judge_input: Mapping[str, Any],
    client: Any,
    config: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    system_prompt = load_judge_system_prompt()
    system_prompt += (
        "\n\n以下是必须遵守的输出 JSON Schema：\n"
        + json.dumps(_schema("judge_output.schema.json"), ensure_ascii=False)
    )
    user_prompt = _render_judge_user(judge_input)
    judge_config = config.get("judge") or {}
    n_judges = max(1, min(int(judge_config.get("n_judges", 3)), 9))
    retries = max(0, int(judge_config.get("max_retries", 2)))
    temperature = float(judge_config.get("temperature", 0.6))

    def run_one(_: int) -> dict[str, Any]:
        return _validated_completion(
            client,
            "judge",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            schema_name="judge_output.schema.json",
            retries=retries,
        )

    successful_by_index: dict[int, dict[str, Any]] = {}
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=n_judges) as executor:
        futures = {
            executor.submit(run_one, index): index for index in range(n_judges)
        }
        for future in as_completed(futures):
            index = futures[future]
            try:
                successful_by_index[index] = future.result()
            except Exception as exc:  # noqa: BLE001 - collect independent judges
                failures.append(str(exc))
    successful = [
        successful_by_index[index] for index in sorted(successful_by_index)
    ]
    required = n_judges // 2 + 1
    if len(successful) < required:
        detail = failures[0][:240] if failures else "未知错误"
        raise RuntimeError(
            f"独立裁判成功 {len(successful)}/{n_judges}，未达到多数 {required}："
            f"{detail}"
        )
    aggregate = aggregate_judges(successful)
    aggregate["judges_effective"] = len(successful)
    aggregate["judges_total"] = n_judges
    if len(successful) < n_judges:
        aggregate["confidence"] = "低"
        aggregate["judge_warning"] = (
            f"仅 {len(successful)}/{n_judges} 份裁判输出有效"
        )
    return successful, aggregate


def derive_patterns(
    judges: Iterable[Mapping[str, Any]],
    aggregate: Mapping[str, Any],
) -> dict[str, Any]:
    votes = Counter(
        item["pattern"]
        for judge in judges
        for item in (judge.get("error_patterns") or [])
    )
    return {
        "schema_version": "1.0",
        "items": [
            {**dict(item), "judge_votes": votes[item["pattern"]]}
            for item in aggregate.get("error_patterns") or []
        ],
    }


def compute_ref_score(judge: Mapping[str, Any]) -> float | None:
    if judge.get("score_status") != "完整评分":
        return None
    return round(
        sum(
            float(judge["A_scores"][dim]) / 5 * weight
            for dim, weight in DIMENSION_WEIGHTS.items()
        ),
        1,
    )


def _ref_band(score: float | None) -> dict[str, str] | None:
    if score is None:
        return None
    if score >= 82.5:
        band = "A"
    elif score >= 79:
        band = "B"
    elif score >= 72:
        band = "C"
    elif score >= 65.5:
        band = "D"
    else:
        band = "E"
    return {
        "band": band,
        "basis": "本轮46条校准候选参考分分位",
        "disclaimer_key": "band_internal_only",
    }


def _duration_fields(duration_s: float) -> tuple[str, str, str]:
    minutes, seconds = divmod(round(duration_s), 60)
    text = f"{minutes}分{seconds:02d}秒"
    if duration_s > 600:
        return (
            text,
            "orange",
            f"超出10分钟上限——真实考场可能被打断（实讲{text}）",
        )
    if duration_s < 120:
        return (
            text,
            "yellow",
            f"本次少于2分钟，按片段练习解释（实讲{text}）",
        )
    return text, "green", f"时长处于本次练习的可用范围（实讲{text}）"


# 以下三个 build_* 是"数字归系统、语言归模型"的落点：报告里的每个数值、
# 颜色等级和参考区间都在这里确定性算出，LLM 只能覆盖 headline/one_line 之类的文字。
def build_metrics(
    blayer: Mapping[str, Any], duration_s: float
) -> list[dict[str, Any]]:
    duration_text, duration_level, duration_note = _duration_fields(duration_s)
    metrics: list[dict[str, Any]] = [
        {
            "key": "duration",
            "value_text": duration_text,
            "ref_text": "考场上限 10 分钟",
            "level": duration_level,
            "detail": duration_note,
        }
    ]

    speech_ratio = float(blayer.get("speech_ratio") or 0)
    metrics.append(
        {
            "key": "speech_ratio",
            "value_text": f"{speech_ratio:.0%}",
            "ref_text": "参考 72–90%",
            "level": "green" if 0.72 <= speech_ratio <= 0.90 else "yellow",
        }
    )

    cpm = int(blayer.get("cpm") or 0)
    if blayer.get("cpm_valid"):
        metrics.append(
            {
                "key": "cpm",
                "value_text": f"约 {cpm} 字/分",
                "ref_text": "舒适区 180–260",
                "level": "green" if 180 <= cpm <= 260 else "yellow",
            }
        )
    else:
        metrics.append(
            {
                "key": "cpm",
                "value_text": "不适用",
                "ref_text": "当前语种不适用中文语速指标",
                "level": "yellow",
            }
        )

    pause_n = int(blayer.get("long_pause_3s_n") or 0)
    metrics.append(
        {
            "key": "long_pause",
            "value_text": f"{pause_n} 次",
            "ref_text": "参考 ≤8 次 / 10 分钟",
            "level": "green" if pause_n <= 8 else "yellow",
        }
    )

    max_silence = float(blayer.get("max_silence_s") or 0)
    if max_silence > 0:
        metrics.append(
            {
                "key": "max_silence",
                "value_text": f"{max_silence:.1f} 秒",
                "ref_text": "超过 15 秒会单独标注",
                "level": "green" if max_silence < 15 else "yellow",
            }
        )

    # 手册：填充词单词≥15次才提，且只提一个；永远是提示项，不参与评分。
    fillers = blayer.get("filler_top5") or []
    if fillers:
        word, count = fillers[0][0], int(fillers[0][1])
        if count >= 15:
            metrics.append(
                {
                    "key": "filler",
                    "value_text": f"“{word}” {count} 次",
                    "ref_text": "仅作提示，不计入评分",
                    "level": "yellow",
                }
            )

    for metric in metrics:
        metric["label"] = METRIC_LABELS[metric["key"]]
    return metrics


def build_stage_bar(segmentation: Mapping[str, Any]) -> list[dict[str, Any]]:
    stage_items = [
        item
        for item in segmentation.get("segments") or []
        if item.get("stage") != "其他"
    ]
    evaluated_s = sum(
        float(item["end"]) - float(item["start"]) for item in stage_items
    )
    bar: list[dict[str, Any]] = []
    for item in stage_items:
        stage = item["stage"]
        ratio = (
            (float(item["end"]) - float(item["start"])) / evaluated_s
            if evaluated_s
            else 0.0
        )
        ref_range = STAGE_REFERENCE_RANGES.get(stage, [0.0, 1.0])
        # 手册 §4.5：偏差超过参考区间 1.5 倍才值得提示，避免把估计值当硬标准。
        severe = ratio > ref_range[1] * 1.5 or (
            ref_range[0] > 0 and ratio < ref_range[0] / 1.5
        )
        entry = {
            "stage": stage,
            "start": float(item["start"]),
            "end": float(item["end"]),
            "ratio": round(ratio, 3),
            "ref_range": ref_range,
            "level": "green" if ref_range[0] <= ratio <= ref_range[1] else "yellow",
        }
        if severe:
            entry["note"] = "与参考区间偏差较大"
        bar.append(entry)
    return bar


def compute_focus_requirement(
    judge: Mapping[str, Any],
    duration_s: float,
) -> dict[str, Any]:
    """按官方权重决定本轮焦点必须落在哪里。

    焦点选错优先级是报告最容易犯的错（把口头禅排在知识错误和超时前面），
    所以这里先算出唯一答案，既写进 prompt 也用于出口校验。
    """

    redlines = [
        flag
        for flag in judge.get("knowledge_flags") or []
        if flag.get("severity") == "红线"
    ]
    if redlines:
        return {
            "kind": "knowledge",
            "dim": "A2",
            "reason": "检出 A2 知识红线，知识准确性优先于任何表达类问题",
            "quote": str(redlines[0].get("quote") or ""),
        }
    if duration_s > 600:
        return {
            "kind": "duration",
            "dim": "duration",
            "reason": "超出 10 分钟上限，考场有被打断的硬后果",
        }

    candidates = [
        (float(score), -DIMENSION_WEIGHTS[dim], dim)
        for dim, score in judge.get("A_scores", {}).items()
        if score is not None and (judge.get("evidence") or {}).get(dim)
    ]
    if candidates:
        candidates.sort()
        score, _, dim = candidates[0]
        if score <= 3.5:
            return {
                "kind": "dimension",
                "dim": dim,
                "reason": (
                    f"{dim} 是本次可观察维度中最弱的一项（{score:g} 分），"
                    "按官方权重优先处理"
                ),
            }
    return {
        "kind": "open",
        "dim": None,
        "reason": "未检出知识红线、超时或明显短板，可自行选择最有训练价值的一点",
    }


def build_data_quality(judge: Mapping[str, Any], *, fallback_used: bool) -> dict[str, Any]:
    total = int(judge.get("judges_total") or 1)
    effective = int(judge.get("judges_effective") or total)
    review_n = sum(
        1
        for items in (judge.get("evidence") or {}).values()
        for item in items or []
        if item.get("needs_audio_review")
    )
    review_n += sum(
        1
        for flag in judge.get("knowledge_flags") or []
        if flag.get("needs_audio_review")
    )
    notices: list[str] = []
    if effective < total:
        notices.append(
            f"本次只有 {effective}/{total} 位独立评委给出了有效结果，评分稳定性偏低"
        )
    if judge.get("confidence") == "低":
        notices.append("转写质量或证据密度不足，建议结合原音回听后再采信细节")
    if fallback_used:
        notices.append("本报告由确定性模板生成，文字表述会比平时朴素")
    if review_n:
        notices.append(f"有 {review_n} 处判断依赖转写存疑句，已标注请你回听核对")
    return {
        "confidence": str(judge.get("confidence") or "中"),
        "judges_effective": effective,
        "judges_total": total,
        "fallback_used": fallback_used,
        "needs_audio_review_n": review_n,
        "notice": "；".join(notices) if notices else None,
    }


METRIC_FALLBACK_HEADLINES = {
    ("duration", "orange"): "超出十分钟上限，真实考场此刻会被打断，收尾来不及展示",
    ("duration", "yellow"): "本次录得较短，报告按片段练习解释",
    ("duration", "green"): "时长落在可用范围，适合做一次完整复盘",
    ("speech_ratio", "green"): "课堂声音整体连贯，节奏没有明显断裂",
    ("speech_ratio", "yellow"): "有一部分时间课堂是安静的，先确认当时在写板书还是卡住了",
    ("cpm", "green"): "语速在容易跟随的区间，考官跟得上你的推导",
    ("cpm", "yellow"): "语速偏离舒适区，结合原音回听判断是否影响理解",
    ("long_pause", "green"): "没有出现密集的长停顿，环节衔接是连续的",
    ("long_pause", "yellow"): "长停顿偏多，多数落在环节交接处，衔接语还没成习惯",
    ("max_silence", "green"): "最长的一次安静仍在可接受范围内",
    ("max_silence", "yellow"): "有一段较长的安静，请在下方图钉里确认当时的动作",
    ("filler", "yellow"): "一个连接词占据了大部分衔接位置，考官容易注意到形式而非内容",
}
_ATTRIBUTION_DEFAULT = {
    "how": "先回听这一段并写下当时的实际动作，再选用与动作对应的讲述方式。",
    "drill": "重录同一处并对照前后版本，确认安静时段是否缩短。",
}


def _normalise_report_anchors(
    report: dict[str, Any],
    *,
    report_id: str,
    session_id: str,
    topic: str,
    duration_s: float,
    judge: Mapping[str, Any],
    blayer: Mapping[str, Any],
    segmentation: Mapping[str, Any],
) -> dict[str, Any]:
    """把所有系统权威字段强制写回，覆盖模型的任何自由发挥。

    模型曾把维度名写成"语言教态""课堂管理"（教态在纯音频版明示不可评），
    也曾自编环节参考区间把超标环节判成 green——这类字段一律不接受模型输入。
    """

    report["schema_version"] = "1.0"
    report["report_id"] = report_id
    report["session_id"] = session_id
    duration_text, duration_level, duration_note = _duration_fields(duration_s)
    headline = report.setdefault("headline", {})
    headline["topic"] = topic
    headline["duration_text"] = duration_text
    headline["duration_level"] = duration_level
    headline["duration_note"] = duration_note
    report["score_status"] = judge["score_status"]
    report["ref_band"] = _ref_band(compute_ref_score(judge))
    report["radar"] = (
        dict(judge["A_scores"])
        if judge["score_status"] == "完整评分"
        else None
    )
    report["disclosure"] = {"unratable_text_key": "audio_only_boundary"}
    report["stage_bar"] = build_stage_bar(segmentation)
    if report.get("score_status") != "完整评分" and not report.get("fragment_notice"):
        report["fragment_notice"] = "本次按片段练习解释；未出现的环节不作缺失惩罚。"
    if report.get("suggestions") is None:
        report["suggestions"] = []

    sound_page = report.setdefault("sound_page", {})
    supplied_metrics = {
        item.get("key"): item
        for item in (sound_page.get("metrics") or [])
        if isinstance(item, Mapping)
    }
    metrics = build_metrics(blayer, duration_s)
    for metric in metrics:
        supplied = supplied_metrics.get(metric["key"]) or {}
        headline_text = str(supplied.get("headline") or "").strip()
        # 模型常把指标名当结论填进 headline，那样用户会看到标签重复三遍。
        if not headline_text or headline_text == metric["label"]:
            headline_text = METRIC_FALLBACK_HEADLINES[
                (metric["key"], metric["level"])
            ]
        metric["headline"] = headline_text
        detail = str(supplied.get("detail") or "").strip()
        if detail:
            metric["detail"] = detail
        elif not metric.get("detail"):
            metric.pop("detail", None)
    sound_page["metrics"] = metrics

    for key in ("timeline", "pins"):
        if sound_page.get(key) is None:
            sound_page[key] = []
    for timeline_item in sound_page["timeline"]:
        if timeline_item.get("evidence") is None:
            timeline_item["evidence"] = []
    for pin in sound_page["pins"]:
        attribution = pin.get("attribution")
        if not isinstance(attribution, dict):
            continue
        variants = attribution.get("variants")
        if not isinstance(variants, dict):
            variants = {}
            attribution["variants"] = variants
        for option in attribution.get("options") or []:
            variant = variants.get(option)
            if not isinstance(variant, dict):
                variants[option] = dict(_ATTRIBUTION_DEFAULT)
                continue
            for field, default in _ATTRIBUTION_DEFAULT.items():
                if not str(variant.get(field) or "").strip():
                    variant[field] = default

    content_page = report.setdefault("content_page", {})
    for key in (
        "dimensions",
        "knowledge_cards",
        "coverage_checklist",
        "borrowable_cards",
    ):
        if content_page.get(key) is None:
            content_page[key] = []
    if not isinstance(content_page.get("stage_compare"), Mapping):
        content_page["stage_compare"] = {"available": False}

    by_dim = {
        item.get("dim"): item
        for item in content_page["dimensions"]
        if isinstance(item, Mapping) and item.get("dim") in DIMENSIONS
    }
    ordered: list[dict[str, Any]] = []
    for dim in DIMENSIONS:
        item = by_dim.get(dim)
        if item is None:
            continue
        item["title_human"] = DIMENSION_TITLES[dim]
        item["score"] = judge["A_scores"][dim]
        item["covered"] = judge["applicability"][dim] == "可观察"
        if item.get("evidence") is None:
            item["evidence"] = []
        if not item["covered"]:
            item["one_line"] = UNCOVERED_ONE_LINE
            item["evidence"] = []
        ordered.append(item)
    if len(ordered) == len(DIMENSIONS):
        content_page["dimensions"] = ordered
    return report


def _quote_matches(left: str, right: str) -> bool:
    left, right = left.strip(), right.strip()
    if not left or not right:
        return False
    return left in right or right in left


def _focus_priority_errors(
    report: Mapping[str, Any], requirement: Mapping[str, Any]
) -> list[str]:
    focus = report.get("focus")
    if not isinstance(focus, Mapping):
        return ["缺少 focus"]
    kind = requirement.get("kind")
    required_dim = requirement.get("dim")
    focus_dim = focus.get("dim")
    phenomenon = focus.get("phenomenon") or {}
    haystack = " ".join(
        str(phenomenon.get("text") or "")
        + str(focus.get("why") or "")
        + str(focus.get("how") or "")
    )

    if kind == "knowledge":
        cards = report.get("content_page", {}).get("knowledge_cards") or []
        matched = any(
            _quote_matches(str(phenomenon.get("quote") or ""), str(card.get("quote") or ""))
            for card in cards
        ) or _quote_matches(
            str(phenomenon.get("quote") or ""), str(requirement.get("quote") or "")
        )
        if focus_dim != "A2" and not matched:
            return [
                "焦点优先级错误：本次检出 A2 知识红线，焦点必须是该知识问题"
                f"（当前 focus.dim={focus_dim!r}）"
            ]
        return []
    if kind == "duration":
        if focus_dim in {"duration", "A1"}:
            return []
        if any(word in haystack for word in ("时长", "超时", "十分钟", "10分钟", "被打断")):
            return []
        return [
            "焦点优先级错误：本次时长越界，焦点必须处理时长或环节配比"
            f"（当前 focus.dim={focus_dim!r}）"
        ]
    if kind == "dimension" and required_dim and focus_dim != required_dim:
        return [
            f"焦点优先级错误：焦点必须落在最弱维度 {required_dim}"
            f"（当前 focus.dim={focus_dim!r}）"
        ]
    return []


def _report_semantic_errors(
    report: Mapping[str, Any],
    judge: Mapping[str, Any],
    *,
    focus_requirement: Mapping[str, Any] | None = None,
    has_reference: bool = False,
) -> list[str]:
    errors: list[str] = []
    content_page = (
        report.get("content_page") if isinstance(report.get("content_page"), Mapping) else {}
    )
    dimensions = content_page.get("dimensions") or []
    seen = [item.get("dim") for item in dimensions if isinstance(item, Mapping)]
    if set(seen) != set(DIMENSIONS) or len(seen) != len(DIMENSIONS):
        errors.append("content_page.dimensions 必须恰好包含 A1–A5 各一条")
    if report.get("score_status") != judge.get("score_status"):
        errors.append("score_status 与裁判聚合结果不一致")
    if judge.get("score_status") != "完整评分" and report.get("radar") is not None:
        errors.append("非完整评分不得输出 radar")

    # 没有参照资料却给出覆盖清单，等于把模型臆测包装成客观标准。
    if not has_reference:
        if content_page.get("coverage_checklist"):
            errors.append("本次会话没有参照资料，coverage_checklist 必须为空数组")
        if content_page.get("borrowable_cards"):
            errors.append("本次会话没有参照资料，borrowable_cards 必须为空数组")

    if focus_requirement:
        errors.extend(_focus_priority_errors(report, focus_requirement))
    return errors


def _quote_ref(item: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        "quote": str(item.get("quote") or ""),
        "t_start": float(item.get("t_start") or 0),
    }
    if item.get("t_end") is not None:
        result["t_end"] = float(item["t_end"])
    if item.get("comment"):
        result["comment"] = str(item["comment"])
    return result


def _clamp(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _one_line(text: Any, fallback: str, *, floor: int, limit: int = 60) -> str:
    """模板报告是出口闸的兜底，必须永远通过校验。

    裁判评语可能只有几个字（"已观察"），不足以撑起一句话；这种情况下
    与其拼接成半句话，不如整句换成不做额外断言的说明。
    """

    cleaned = " ".join(str(text or "").split())
    return _clamp(cleaned if len(cleaned) >= floor else fallback, limit)


def _suggestion_for(
    dim: str, evidence: Mapping[str, Any], *, suggestion_id: str
) -> dict[str, Any]:
    recipe = DIMENSION_RECIPES[dim]
    short_title = DIMENSION_TITLES[dim].split("——", 1)[0]
    return {
        "id": suggestion_id,
        "page": "sound" if dim == "A4" else "content",
        "dim": dim,
        "phenomenon": {
            "text": _one_line(
                evidence.get("comment"),
                f"{short_title}上可引用的证据偏少，下一次需要在录音里留下更明确的教学动作。",
                floor=10,
                limit=100,
            ),
            "quote": str(evidence.get("quote") or "本片段缺少可引用原话"),
            "t_start": float(evidence.get("t_start") or 0),
            **(
                {"t_end": float(evidence["t_end"])}
                if evidence.get("t_end") is not None
                else {}
            ),
        },
        **recipe,
    }


def _duration_suggestion(
    evidence: Mapping[str, Any], *, suggestion_id: str, duration_text: str
) -> dict[str, Any]:
    return {
        "id": suggestion_id,
        "page": "sound",
        "dim": "duration",
        "phenomenon": {
            "text": f"本次实讲{duration_text}，越过了十分钟上限，收尾环节被压到了最后。",
            "quote": str(evidence.get("quote") or "本片段缺少可引用原话"),
            "t_start": float(evidence.get("t_start") or 0),
            **(
                {"t_end": float(evidence["t_end"])}
                if evidence.get("t_end") is not None
                else {}
            ),
        },
        "why": "超时在真实考场有硬后果：你会在小结前被打断，收尾与作业没有展示机会。",
        "how": "把讲得最久的那个环节里重复的一轮论证删掉，直接接下一环节。",
        "drill": "下次带计时器练：讲到六分钟就强制转入巩固，讲不完也转，录完核对小结是否讲完整。",
    }


def build_template_report(
    *,
    report_id: str,
    session_id: str,
    topic: str,
    transcript: Mapping[str, Any],
    blayer: Mapping[str, Any],
    segmentation: Mapping[str, Any],
    judge: Mapping[str, Any],
    user_events: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministic safety report used only after report-LLM validation fails."""

    normalised = _normalise_transcript(transcript)
    duration_s = normalised["duration_s"]
    duration_text, _, _ = _duration_fields(duration_s)
    requirement = compute_focus_requirement(judge, duration_s)
    ranked = sorted(
        (
            (float(score), dim)
            for dim, score in judge["A_scores"].items()
            if score is not None and judge["evidence"].get(dim)
        ),
        key=lambda pair: (pair[0], DIMENSIONS.index(pair[1])),
    )
    fallback_evidence = {
        "quote": normalised["segments"][0]["text"],
        "t_start": normalised["segments"][0]["start"],
        "t_end": normalised["segments"][0]["end"],
        "comment": "本片段可观察信息有限，先固定课堂主线",
    }

    def evidence_for(dim: str) -> dict[str, Any]:
        items = judge["evidence"].get(dim) or []
        return dict(items[0]) if items else dict(fallback_evidence)

    # 模板报告也必须服从同一套焦点优先级，否则降级后用户看到的重点会漂移。
    if requirement["kind"] == "duration":
        focus_dim = "duration"
        focus = _duration_suggestion(
            evidence_for(ranked[0][1] if ranked else "A1"),
            suggestion_id="focus-1",
            duration_text=duration_text,
        )
    else:
        focus_dim = requirement.get("dim") or (ranked[0][1] if ranked else "A1")
        if focus_dim not in DIMENSION_RECIPES:
            focus_dim = ranked[0][1] if ranked else "A1"
        focus = _suggestion_for(
            focus_dim, evidence_for(focus_dim), suggestion_id="focus-1"
        )

    suggestions: list[dict[str, Any]] = []
    for _, dim in ranked:
        if dim == focus_dim or not judge["evidence"].get(dim):
            continue
        suggestions.append(
            _suggestion_for(
                dim,
                judge["evidence"][dim][0],
                suggestion_id=f"suggestion-{len(suggestions) + 1}",
            )
        )
        if len(suggestions) == 2:
            break

    strongest = max(
        (
            (float(score), dim)
            for dim, score in judge["A_scores"].items()
            if score is not None and judge["evidence"].get(dim)
        ),
        default=(0.0, ranked[0][1] if ranked else "A1"),
    )[1]
    keep_evidence = evidence_for(strongest)
    metrics = build_metrics(blayer, duration_s)
    for metric in metrics:
        metric["headline"] = METRIC_FALLBACK_HEADLINES[
            (metric["key"], metric["level"])
        ]

    stage_quality = {
        item["stage"]: item["one_line"]
        for item in judge.get("stage_quality") or []
    }
    stage_bar = build_stage_bar(segmentation)
    timeline = [
        {
            "stage": item["stage"],
            "start": item["start"],
            "end": item["end"],
            "one_line": _one_line(
                stage_quality.get(item["stage"]),
                "已定位该环节，本次只呈现时间分配，不补写未观察到的教学效果。",
                floor=8,
            ),
            "evidence": [],
        }
        for item in stage_bar
    ]

    board_events = [
        item
        for item in (user_events or [])
        if item.get("type") == "board_writing"
    ]
    pins = []
    pauses = sorted(
        blayer.get("pause_spans") or [],
        key=lambda item: item["end"] - item["start"],
        reverse=True,
    )
    if pauses:
        pause = pauses[0]
        prefill = (
            "写板书"
            if any(
                _overlaps(
                    float(pause["start"]),
                    float(pause["end"]),
                    [(float(item["start"]), float(item.get("end", item["start"])))],
                )
                for item in board_events
            )
            else None
        )
        pins.append(
            {
                "id": "pause-1",
                "type": "max_silence",
                "t_start": float(pause["start"]),
                "t_end": float(pause["end"]),
                "neutral_text": "这一处出现了本次最长的内部安静",
                "attribution": {
                    "question": "当时你在？",
                    "options": ["写板书", "卡住了", "其他"],
                    "prefill": prefill,
                    "variants": {
                        "写板书": {
                            "how": "写板书时同步口播正在写的关键词，让课堂声音保持连续。",
                            "drill": "单独录一次板书段，回听安静区间是否缩短。",
                        },
                        "卡住了": {
                            "how": "把这处前后两句合成一个固定讲解单元，先说结论再补理由。",
                            "drill": "不看稿连续复述这个讲解单元三遍，每遍都控制在同一顺序。",
                        },
                        "其他": {
                            "how": "先回听这一段并写下当时的实际动作，再选用与动作对应的讲述方式。",
                            "drill": "重录同一处并对照前后版本，确认安静时段是否缩短。",
                        },
                    },
                },
            }
        )

    dimensions = []
    for dim in DIMENSIONS:
        covered = judge["applicability"][dim] == "可观察"
        source_evidence = judge["evidence"].get(dim) or []
        dimensions.append(
            {
                "dim": dim,
                "title_human": DIMENSION_TITLES[dim],
                "score": judge["A_scores"][dim],
                "covered": covered,
                "one_line": (
                    _one_line(
                        source_evidence[0].get("comment"),
                        f"{DIMENSION_TITLES[dim].split('——', 1)[0]}"
                        "已被本次录音覆盖，判断以下方原话证据为准。",
                        floor=12,
                    )
                    if covered and source_evidence
                    else UNCOVERED_ONE_LINE
                ),
                "evidence": [_quote_ref(item) for item in source_evidence[:3]],
            }
        )
    knowledge_cards = [
        {
            "quote": str(item["quote"]),
            "t_start": float(item.get("t_start") or 0),
            "severity": str(item.get("severity") or "风险提示"),
            "text": f"转写显示“{item['quote']}”；{item['issue']}，请结合原音核对。",
            "needs_audio_review": bool(item["needs_audio_review"]),
        }
        for item in judge.get("knowledge_flags") or []
    ]
    focus_label = (
        "时长控制"
        if focus_dim == "duration"
        else DIMENSION_TITLES[focus_dim].split("——", 1)[0]
    )
    report = {
        "schema_version": "1.0",
        "report_id": report_id,
        "session_id": session_id,
        "headline": {
            "topic": topic,
            "conclusion": (
                f"本次在“{DIMENSION_TITLES[strongest].split('——', 1)[0]}”上"
                f"留下了较清楚的课堂证据；当前最主要的约束是“{focus_label}”，"
                "下一轮先只带着首要焦点重录同一段。"
            ),
        },
        "score_status": judge["score_status"],
        "data_quality": build_data_quality(judge, fallback_used=True),
        "stage_bar": stage_bar,
        "focus": focus,
        "suggestions": suggestions,
        "keep": {
            "text": (
                f"在“{DIMENSION_TITLES[strongest].split('——', 1)[0]}”中，"
                f"{keep_evidence.get('comment') or '你留下了一处具体、可回听的教学动作'}；"
                "下一次继续保留这个做法。"
            ),
            "quote": str(keep_evidence.get("quote") or fallback_evidence["quote"]),
            "t_start": float(keep_evidence.get("t_start") or 0),
            **(
                {"t_end": float(keep_evidence["t_end"])}
                if keep_evidence.get("t_end") is not None
                else {}
            ),
        },
        "sound_page": {
            "metrics": metrics,
            "timeline": timeline,
            "pins": pins,
        },
        "content_page": {
            "dimensions": dimensions,
            "knowledge_cards": knowledge_cards,
            "coverage_checklist": [],
            "stage_compare": {"available": False},
            "borrowable_cards": [],
        },
        "disclosure": {"unratable_text_key": "audio_only_boundary"},
    }
    report = _normalise_report_anchors(
        report,
        report_id=report_id,
        session_id=session_id,
        topic=topic,
        duration_s=duration_s,
        judge=judge,
        blayer=blayer,
        segmentation=segmentation,
    )
    report["data_quality"] = build_data_quality(judge, fallback_used=True)
    errors = validate_report(report)
    errors.extend(
        _report_semantic_errors(report, judge, focus_requirement=requirement)
    )
    if errors:
        raise RuntimeError("模板报告未通过校验：" + "；".join(errors[:8]))
    return report


def generate_report(
    *,
    report_id: str,
    session_id: str,
    topic: str,
    transcript: Mapping[str, Any],
    blayer: Mapping[str, Any],
    segmentation: Mapping[str, Any],
    judge: Mapping[str, Any],
    patterns: Mapping[str, Any],
    user_events: Iterable[Mapping[str, Any]] | None,
    client: Any,
    config: Mapping[str, Any],
    reference: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    system_prompt = (PROMPT_DIR / "report_generator.md").read_text(
        encoding="utf-8"
    )
    system_prompt += (
        "\n\n以下是必须遵守的输出 JSON Schema：\n"
        + json.dumps(_schema("report.schema.json"), ensure_ascii=False)
    )
    duration_s = _normalise_transcript(transcript)["duration_s"]
    requirement = compute_focus_requirement(judge, duration_s)
    has_reference = bool((reference or {}).get("knowledge_points"))
    input_payload = {
        "report_id": report_id,
        "session_id": session_id,
        "session": {"topic": topic, "duration_s": duration_s},
        "focus_requirement": requirement,
        "judge_output": judge,
        "blayer": blayer,
        "stage_segments": segmentation["segments"],
        "patterns": patterns,
        "user_events": list(user_events or []),
        "reference": reference or None,
    }
    report_config = config.get("report") or {}
    max_regenerations = max(0, int(report_config.get("max_regenerations", 2)))
    feedback = ""
    validation_history: list[list[str]] = []
    for _ in range(max_regenerations + 1):
        candidate = client.complete_json(
            "report",
            system_prompt=system_prompt,
            user_prompt=(
                "请把下面的评估数据生成完整报告 JSON：\n"
                + json.dumps(input_payload, ensure_ascii=False)
                + feedback
            ),
            temperature=float(report_config.get("temperature", 0.8)),
        )
        candidate = _normalise_report_anchors(
            candidate,
            report_id=report_id,
            session_id=session_id,
            topic=topic,
            duration_s=duration_s,
            judge=judge,
            blayer=blayer,
            segmentation=segmentation,
        )
        candidate["data_quality"] = build_data_quality(
            judge, fallback_used=False
        )
        errors = validate_report(candidate)
        errors.extend(
            _report_semantic_errors(
                candidate,
                judge,
                focus_requirement=requirement,
                has_reference=has_reference,
            )
        )
        if not errors:
            return candidate, {
                "fallback_used": False,
                "validation_attempts": len(validation_history) + 1,
                "validation_errors": validation_history,
            }
        validation_history.append(errors)
        feedback = (
            "\n\n上一次报告未通过出口校验，请只返回修正后的完整 JSON。"
            "\n违规项：\n- "
            + "\n- ".join(errors[:16])
        )

    fallback = build_template_report(
        report_id=report_id,
        session_id=session_id,
        topic=topic,
        transcript=transcript,
        blayer=blayer,
        segmentation=segmentation,
        judge=judge,
        user_events=user_events,
    )
    return fallback, {
        "fallback_used": True,
        "validation_attempts": max_regenerations + 1,
        "validation_errors": validation_history,
    }


def run_analysis_pipeline(
    *,
    session_id: str,
    topic: str,
    topic_id: str | None,
    transcript: Mapping[str, Any],
    output_dir: str | Path,
    user_events: Iterable[Mapping[str, Any]] | None = None,
    reference: Mapping[str, Any] | None = None,
    fragment_mode: bool | None = None,
    client: Any | None = None,
    config: Mapping[str, Any] | None = None,
    report_id: str | None = None,
    stage_event: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Run S2–S6 and persist every standard intermediate artifact."""

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    normalised = _normalise_transcript(transcript)
    llm_config = dict(config or getattr(client, "config", None) or load_llm_config())
    llm_client = client or LLMClient(llm_config)
    rid = report_id or uuid.uuid4().hex[:12]
    events = stage_event or (lambda _action, _stage: None)
    paths: dict[str, str] = {}

    events("start", "acoustic")
    initial_bl = analyze_transcript(normalised)
    paths["blayer_initial"] = _write_json(
        output / "blayer_initial.json", initial_bl
    )
    events("done", "acoustic")

    events("start", "segmenter")
    segmentation = segment_transcript(normalised, llm_client, llm_config)
    paths["segments"] = _write_json(output / "segments.json", segmentation)
    blayer = analyze_transcript(
        normalised, stage_segments=segmentation["segments"]
    )
    paths["blayer"] = _write_json(output / "blayer.json", blayer)
    events("done", "segmenter")

    judge_input = build_judge_input(
        session_id=session_id,
        topic=topic,
        topic_id=topic_id,
        transcript=normalised,
        blayer=blayer,
        segmentation=segmentation,
        user_events=user_events,
        reference=reference,
        fragment_mode=fragment_mode,
    )
    judge_input_errors = _schema_errors(
        judge_input, "judge_input.schema.json"
    )
    if judge_input_errors:
        raise StageValidationError(
            "judge_input 未通过校验：" + "；".join(judge_input_errors[:8])
        )
    paths["judge_input"] = _write_json(output / "judge_input.json", judge_input)

    events("start", "judge")
    raw_judges, judge = judge_transcript(judge_input, llm_client, llm_config)
    paths["judge_raw"] = _write_json(output / "judge_raw.json", raw_judges)
    paths["judge"] = _write_json(output / "judge.json", judge)
    events("done", "judge")

    events("start", "patterns")
    patterns = derive_patterns(raw_judges, judge)
    paths["patterns"] = _write_json(output / "patterns.json", patterns)
    events("done", "patterns")

    events("start", "report")
    report, report_meta = generate_report(
        report_id=rid,
        session_id=session_id,
        topic=topic,
        transcript=normalised,
        blayer=blayer,
        segmentation=segmentation,
        judge=judge,
        patterns=patterns,
        user_events=user_events,
        client=llm_client,
        config=llm_config,
        reference=reference,
    )
    paths["report"] = _write_json(output / "report.json", report)
    paths["report_generation"] = _write_json(
        output / "report_generation.json", report_meta
    )
    events("done", "report")

    manifest = {
        "schema_version": "1.0",
        "session_id": session_id,
        "report_id": rid,
        "score_status": report["score_status"],
        "ref_score": compute_ref_score(judge),
        "ref_band": (report.get("ref_band") or {}).get("band"),
        "fragment_mode": judge_input["session"]["fragment_mode"],
        "report_fallback_used": report_meta["fallback_used"],
        "artifacts": paths,
    }
    paths["manifest"] = _write_json(output / "pipeline_manifest.json", manifest)
    return {
        **manifest,
        "report": report,
        "judge": judge,
        "segmentation": segmentation,
        "blayer": blayer,
        "patterns": patterns,
        "artifacts": paths,
    }
