"""报告生成校验器（S6 出口闸）。

规则来源：《分析呈现与建议生成规范v2》/ 手册v1第4章。
LLM 产出的 report JSON 必须全部通过；未通过→带违规原因重生成（最多2次）→仍失败则降级为模板报告并告警。
"""
from __future__ import annotations
import json
import re
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas"

# 禁止词表：无动作动词（规范§7）。命中即打回。
BANNED_WORDS = ["加强", "注意", "提高", "多练习", "多加练习", "有待提升", "不合格", "较差"]
# 对比卡语气红线（规范§5）
BANNED_IN_CARDS = ["标准答案", "正确讲法"]
# v1 是纯音频版：画面类练法用户无法从报告里验证，写了等于给不可评维度发指令。
BANNED_VISUAL_ACTIONS = ["镜子", "手势", "眼神", "仪态", "站姿", "表情", "板书工整", "肢体"]
ALLOWED_LEVELS = {"green", "yellow", "orange"}
ALLOWED_METRIC_KEYS = {
    "duration",
    "speech_ratio",
    "cpm",
    "long_pause",
    "max_silence",
    "filler",
}
# drill 必须落到可执行、可验收的量，否则只是换了说法的"多练习"。
DRILL_CONCRETENESS = re.compile(
    r"\d|[一二三四五六七八九十两]\s*(次|遍|分钟|秒|轮|条|天|句)|每天|每次|直到|目标|不超过|以内|核对|打勾"
)
TEMPLATE_ONE_LINERS = ("整体较好", "表现不错", "已找到可回听证据", "已识别", "已完成")


def _iter_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iter_strings(v)


def _iter_key_values(obj, target_key, path="$"):
    if isinstance(obj, dict):
        for key, value in obj.items():
            next_path = f"{path}.{key}"
            if key == target_key:
                yield next_path, value
            yield from _iter_key_values(value, target_key, next_path)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from _iter_key_values(value, target_key, f"{path}[{index}]")


def validate_report(report: dict) -> list[str]:
    """返回违规清单；空列表=通过。"""
    errors: list[str] = []

    # 1. JSON Schema
    try:
        import jsonschema
        schema = json.loads((SCHEMA_DIR / "report.schema.json").read_text(encoding="utf-8"))
        v = jsonschema.Draft7Validator(schema)
        errors += [f"schema: {e.message}" for e in v.iter_errors(report)]
    except ImportError:
        errors.append("jsonschema 未安装，无法执行结构校验")

    # 2. 数量约束：焦点1 + 建议≤2 + 保持项必有（schema 已保 required，此处双保险）
    if len(report.get("suggestions", [])) > 2:
        errors.append("主建议总数超过3条(焦点1+建议2)")

    # 3. 禁止词表——只查建议的动作字段(how/drill)：规则针对"无动作动词的建议"，
    #    描述性文字(why/现象)中出现"注意到"等属正常汉语，不误伤。
    action_texts = []
    for sug in [report.get("focus")] + list(report.get("suggestions", [])):
        if sug:
            action_texts += [sug.get("how", ""), sug.get("drill", "")]
    for pin in report.get("sound_page", {}).get("pins", []) or []:
        for v in (pin.get("attribution", {}).get("variants", {}) or {}).values():
            action_texts += [v.get("how", ""), v.get("drill", "")]
    for s in action_texts:
        for w in BANNED_WORDS:
            if w in s:
                errors.append(f"禁止词命中(建议动作字段): '{w}' in '{s[:40]}…'")
        for w in BANNED_VISUAL_ACTIONS:
            if w in s:
                errors.append(
                    f"纯音频版不得给画面类练法: '{w}' in '{s[:40]}…'"
                )

    # 3b. 建议四段式的可执行性：练法必须落到次数/时长/验收标准。
    for sug in [report.get("focus")] + list(report.get("suggestions", [])):
        if not sug:
            continue
        drill = str(sug.get("drill") or "")
        if not DRILL_CONCRETENESS.search(drill):
            errors.append(
                f"建议 {sug.get('id')} 的 drill 缺少次数/时长/验收标准: '{drill[:40]}…'"
            )

    # 3c. 结论先行、数字退后：一句话总评里不允许出现数字。
    conclusion = str(report.get("headline", {}).get("conclusion") or "")
    if re.search(r"[0-9]|％|%", conclusion):
        errors.append(f"headline.conclusion 不得出现数字: '{conclusion[:40]}…'")

    # 4. 对比卡语气红线
    for card in report.get("content_page", {}).get("borrowable_cards", []) or []:
        for s in _iter_strings(card):
            for w in BANNED_IN_CARDS:
                if w in s:
                    errors.append(f"对比卡语气红线: '{w}'")

    # 5. 部分评分不得画雷达
    if report.get("score_status") == "部分评分" and report.get("radar") is not None:
        errors.append("部分评分不得输出完整雷达(radar应为null)")

    # 6. 颜色合法性（schema enum 已保，冗余防御）
    for s in _iter_strings(report):
        if re.search(r"\bred\b", s):
            errors.append("出现红色语义")
            break
    for path, level in _iter_key_values(report, "level"):
        if level not in ALLOWED_LEVELS:
            errors.append(f"非法颜色等级: {path}={level!r}")
        if level == "orange":
            allowed = False
            if path.startswith("$.sound_page.metrics["):
                match = re.match(r"\$\.sound_page\.metrics\[(\d+)\]\.level", path)
                if match:
                    metrics = report.get("sound_page", {}).get("metrics", [])
                    index = int(match.group(1))
                    allowed = (
                        index < len(metrics)
                        and metrics[index].get("key") == "duration"
                    )
            if not allowed:
                errors.append(f"orange 仅允许用于时长越界: {path}")

    # 7. 建议引用必须带时间戳（证据可跳转）
    for sug in [report.get("focus")] + list(report.get("suggestions", [])):
        if sug and sug.get("phenomenon", {}).get("t_start") is None:
            errors.append(f"建议 {sug.get('id')} 现象引用缺时间戳")

    # 8. 知识风险必须明确是转写证据，并给出回听/核对动作。
    for card in report.get("content_page", {}).get("knowledge_cards", []) or []:
        text = card.get("text", "")
        if not text.startswith("转写显示"):
            errors.append("知识卡必须以“转写显示”开头")
        if card.get("needs_audio_review") and not any(
            word in text for word in ("回听", "核对", "复核")
        ):
            errors.append("需音频复核的知识卡必须提示回听或核对")

    # 9. 可借鉴卡必须持续声明其不参与评分。
    for card in report.get("content_page", {}).get("borrowable_cards", []) or []:
        if "永不计分" not in card.get("source_note", ""):
            errors.append("可借鉴卡 source_note 必须包含“永不计分”")

    # 10. 每个归因选项都要能即时改写建议，不能出现点了却无反馈。
    for pin in report.get("sound_page", {}).get("pins", []) or []:
        attribution = pin.get("attribution")
        if not attribution:
            continue
        variants = attribution.get("variants", {})
        for option in attribution.get("options", []):
            variant = variants.get(option)
            if not isinstance(variant, dict) or not variant.get("how") or not variant.get("drill"):
                errors.append(
                    f"归因图钉 {pin.get('id')} 的选项“{option}”缺 how/drill variant"
                )

    # 11. 声学指标卡：key 受控、不重复、必含时长，且 headline 必须是人话结论。
    metrics = report.get("sound_page", {}).get("metrics", []) or []
    seen_keys: set[str] = set()
    for metric in metrics:
        key = metric.get("key")
        if key not in ALLOWED_METRIC_KEYS:
            errors.append(f"未知的指标 key: {key!r}")
        if key in seen_keys:
            errors.append(f"指标 key 重复: {key!r}")
        seen_keys.add(key)
        headline = str(metric.get("headline") or "").strip()
        label = str(metric.get("label") or "").strip()
        if headline and label and headline == label:
            errors.append(
                f"指标 {key} 的 headline 只写了指标名，未给出人话结论"
            )
    if metrics and "duration" not in seen_keys:
        errors.append("声学指标缺少 duration 卡片（首屏时长事实依赖它）")

    # 12. 维度一句话：不许模板话，也不许把证据重复成括注。
    for item in report.get("content_page", {}).get("dimensions", []) or []:
        one_line = str(item.get("one_line") or "")
        if "（证据" in one_line or "(证据" in one_line:
            errors.append(
                f"{item.get('dim')} 的 one_line 不应带“（证据：…）”括注，证据已单列"
            )
        if item.get("covered") and any(
            phrase in one_line for phrase in TEMPLATE_ONE_LINERS
        ):
            errors.append(f"{item.get('dim')} 的 one_line 是模板话: '{one_line[:30]}…'")

    # 13. 建议 id 唯一，否则前端列表 key 冲突、归因回传也会串。
    ids = [
        sug.get("id")
        for sug in [report.get("focus")] + list(report.get("suggestions", []))
        if sug
    ]
    if len(ids) != len(set(ids)):
        errors.append(f"焦点与建议的 id 重复: {ids}")

    return errors


if __name__ == "__main__":
    import sys
    rep = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    errs = validate_report(rep)
    print("PASS" if not errs else "\n".join(errs))
    sys.exit(0 if not errs else 1)
