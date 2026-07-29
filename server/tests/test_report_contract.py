"""报告契约测试。

这里守的是"前端唯一消费对象"这条边界：schema、validators、mock 与 stages.py 的
确定性写回必须一致。任何一处漂移都会让用户看到假数字或空白区块。
"""
from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path

from engine.report.validators import validate_report
from server.pipeline.stages import (
    UNCOVERED_ONE_LINE,
    build_data_quality,
    build_metrics,
    build_stage_bar,
    build_template_report,
    compute_focus_requirement,
    load_judge_system_prompt,
    _normalise_report_anchors,
    _render_judge_user,
)

ROOT = Path(__file__).resolve().parents[2]
MOCK_REPORT = ROOT / "web" / "src" / "mock" / "report_demo.json"


def _judge(
    *,
    scores: dict[str, float] | None = None,
    applicability: dict[str, str] | None = None,
    knowledge_flags: list[dict] | None = None,
    status: str = "完整评分",
) -> dict:
    dims = ("A1", "A2", "A3", "A4", "A5")
    scores = scores or {dim: 4.0 for dim in dims}
    applicability = applicability or {dim: "可观察" for dim in dims}
    return {
        "score_status": status,
        "A_scores": scores,
        "applicability": applicability,
        "evidence": {
            dim: [
                {
                    "quote": f"{dim}原话",
                    "t_start": 10.0,
                    "t_end": 12.0,
                    "comment": f"{dim}的判断依据来自这句完整表述。",
                    "needs_audio_review": False,
                }
            ]
            for dim in dims
            if applicability[dim] == "可观察"
        },
        "knowledge_flags": knowledge_flags or [],
        "error_patterns": [],
        "stage_quality": [],
        "confidence": "高",
        "judges_effective": 3,
        "judges_total": 3,
    }


_BLAYER = {
    "speech_ratio": 0.81,
    "cpm": 238,
    "cpm_valid": True,
    "long_pause_3s_n": 4,
    "max_silence_s": 28.0,
    "filler_top5": [["就是", 20]],
}
_TRANSCRIPT = {
    "duration_s": 726.0,
    "text": "同学们好，上节课我们认识了分数，今天来看小数的意义。",
    "segments": [
        {"start": 0.0, "end": 12.0, "text": "同学们好，上节课我们认识了分数", "conf": 0.98, "low_conf": False},
        {"start": 130.0, "end": 305.0, "text": "把1平均分成10份，每一份就是十分之一", "conf": 0.97, "low_conf": False},
        {"start": 680.0, "end": 726.0, "text": "回家找一找生活中的小数", "conf": 0.96, "low_conf": False},
    ],
}
_SEGMENTATION = {
    "segments": [
        {"stage": "导入", "start": 0.0, "end": 130.0},
        {"stage": "新授", "start": 130.0, "end": 590.0},
        {"stage": "巩固", "start": 590.0, "end": 680.0},
        {"stage": "小结收尾", "start": 680.0, "end": 726.0},
    ]
}


class MockContractTests(unittest.TestCase):
    def test_frontend_mock_satisfies_report_contract(self) -> None:
        report = json.loads(MOCK_REPORT.read_text(encoding="utf-8"))
        self.assertEqual(validate_report(report), [])

    def test_mock_metrics_carry_presentation_fields(self) -> None:
        """前端直接渲染 label/value_text/ref_text，不再正则解析散文。"""
        report = json.loads(MOCK_REPORT.read_text(encoding="utf-8"))
        for metric in report["sound_page"]["metrics"]:
            self.assertTrue(metric["label"])
            self.assertTrue(metric["value_text"])
            self.assertTrue(metric["ref_text"])
            self.assertNotEqual(metric["headline"], metric["label"])

    def test_mock_stage_bar_has_reference_ranges(self) -> None:
        report = json.loads(MOCK_REPORT.read_text(encoding="utf-8"))
        for stage in report["stage_bar"]:
            low, high = stage["ref_range"]
            self.assertLess(low, high)
            expected = "green" if low <= stage["ratio"] <= high else "yellow"
            self.assertEqual(stage["level"], expected)


class DeterministicFieldTests(unittest.TestCase):
    def test_metric_keys_are_whitelisted_and_unique(self) -> None:
        metrics = build_metrics(_BLAYER, 726.0)
        keys = [metric["key"] for metric in metrics]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("duration", keys)
        self.assertEqual(metrics[0]["value_text"], "12分06秒")
        self.assertEqual(metrics[0]["level"], "orange")

    def test_filler_metric_needs_fifteen_hits(self) -> None:
        quiet = dict(_BLAYER, filler_top5=[["就是", 14]])
        self.assertNotIn(
            "filler", [metric["key"] for metric in build_metrics(quiet, 500.0)]
        )

    def test_stage_ratios_are_normalised_over_evaluated_time(self) -> None:
        bar = build_stage_bar(
            {
                "segments": [
                    {"stage": "导入", "start": 0.0, "end": 100.0},
                    {"stage": "新授", "start": 100.0, "end": 500.0},
                    {"stage": "其他", "start": 500.0, "end": 900.0},
                ]
            }
        )
        self.assertEqual([item["stage"] for item in bar], ["导入", "新授"])
        self.assertAlmostEqual(sum(item["ratio"] for item in bar), 1.0, places=2)


class FocusPriorityTests(unittest.TestCase):
    def test_knowledge_redline_outranks_overtime(self) -> None:
        focus = compute_focus_requirement(
            _judge(
                knowledge_flags=[
                    {"severity": "红线", "quote": "0.5比0.50小", "issue": "大小比较错误"}
                ]
            ),
            duration_s=900.0,
        )
        self.assertEqual(focus["kind"], "knowledge")
        self.assertEqual(focus["dim"], "A2")

    def test_overtime_outranks_weak_dimension(self) -> None:
        focus = compute_focus_requirement(
            _judge(scores={"A1": 4.0, "A2": 4.0, "A3": 4.0, "A4": 2.0, "A5": 4.0}),
            duration_s=720.0,
        )
        self.assertEqual(focus["kind"], "duration")

    def test_weakest_dimension_breaks_ties_by_official_weight(self) -> None:
        focus = compute_focus_requirement(
            _judge(scores={"A1": 3.0, "A2": 3.0, "A3": 4.0, "A4": 4.0, "A5": 4.0}),
            duration_s=540.0,
        )
        self.assertEqual(focus["kind"], "dimension")
        self.assertEqual(focus["dim"], "A2")

    def test_clean_run_leaves_focus_open(self) -> None:
        focus = compute_focus_requirement(
            _judge(scores={dim: 4.5 for dim in ("A1", "A2", "A3", "A4", "A5")}),
            duration_s=540.0,
        )
        self.assertEqual(focus["kind"], "open")


class DataQualityTests(unittest.TestCase):
    def test_full_agreement_reports_no_notice(self) -> None:
        quality = build_data_quality(_judge(), fallback_used=False)
        self.assertEqual(quality["confidence"], "高")
        self.assertIsNone(quality["notice"])

    def test_missing_judges_and_fallback_surface_a_notice(self) -> None:
        judge = dict(_judge(), judges_effective=2, confidence="低")
        quality = build_data_quality(judge, fallback_used=True)
        self.assertEqual(quality["judges_effective"], 2)
        self.assertTrue(quality["fallback_used"])
        self.assertIn("2/3", quality["notice"])
        self.assertIn("模板", quality["notice"])


class NormaliseAnchorTests(unittest.TestCase):
    def _normalise(self, report: dict, judge: dict) -> dict:
        return _normalise_report_anchors(
            report,
            report_id="r-1",
            session_id="s-1",
            topic="小数的意义",
            duration_s=726.0,
            judge=judge,
            blayer=_BLAYER,
            segmentation=_SEGMENTATION,
        )

    def test_model_invented_numbers_and_titles_are_overwritten(self) -> None:
        judge = _judge()
        report = self._normalise(
            {
                "headline": {"topic": "模型自编课题", "duration_text": "8分00秒", "duration_level": "green"},
                "score_status": "不适用",
                "radar": {"A1": 5.0, "A2": 5.0, "A3": 5.0, "A4": 5.0, "A5": 5.0},
                "stage_bar": [
                    {"stage": "新授", "start": 0, "end": 10, "ratio": 0.1, "ref_range": [0.0, 1.0], "level": "green"}
                ],
                "sound_page": {
                    "metrics": [
                        {"key": "speech_ratio", "label": "自编标签", "value_text": "99%", "ref_text": "自编区间", "level": "green", "headline": "发声占比"}
                    ],
                    "timeline": [],
                    "pins": [],
                },
                "content_page": {
                    "dimensions": [
                        {"dim": dim, "title_human": "教态与板书", "score": 5.0, "covered": True, "one_line": "模型自评满分。", "evidence": []}
                        for dim in ("A1", "A2", "A3", "A4", "A5")
                    ]
                },
            },
            judge,
        )

        self.assertEqual(report["headline"]["topic"], "小数的意义")
        self.assertEqual(report["headline"]["duration_text"], "12分06秒")
        self.assertEqual(report["headline"]["duration_level"], "orange")
        self.assertEqual(report["score_status"], "完整评分")
        self.assertEqual(report["radar"], judge["A_scores"])
        self.assertEqual(
            [item["stage"] for item in report["stage_bar"]],
            ["导入", "新授", "巩固", "小结收尾"],
        )

        speech = next(
            item for item in report["sound_page"]["metrics"] if item["key"] == "speech_ratio"
        )
        self.assertEqual(speech["label"], "发声占比")
        self.assertEqual(speech["value_text"], "81%")
        self.assertEqual(speech["ref_text"], "参考 72–90%")
        # headline 只写了指标名，必须退回系统兜底句而不是原样透传。
        self.assertNotEqual(speech["headline"], speech["label"])

        for item in report["content_page"]["dimensions"]:
            self.assertNotIn("教态", item["title_human"])
            self.assertEqual(item["score"], judge["A_scores"][item["dim"]])

    def test_uncovered_dimension_text_meets_schema_floor(self) -> None:
        judge = _judge(
            scores={"A1": 4.0, "A2": 4.0, "A3": 4.0, "A4": 4.0, "A5": None},
            applicability={
                "A1": "可观察",
                "A2": "可观察",
                "A3": "可观察",
                "A4": "可观察",
                "A5": "未覆盖",
            },
            status="部分评分",
        )
        report = self._normalise(
            {
                "content_page": {
                    "dimensions": [
                        {"dim": dim, "title_human": "x", "covered": True, "one_line": "模型推测这一维也不错。", "evidence": [{"quote": "推测", "t_start": 1}]}
                        for dim in ("A1", "A2", "A3", "A4", "A5")
                    ]
                }
            },
            judge,
        )
        a5 = report["content_page"]["dimensions"][-1]
        self.assertFalse(a5["covered"])
        self.assertEqual(a5["one_line"], UNCOVERED_ONE_LINE)
        self.assertGreaterEqual(len(a5["one_line"]), 12)
        self.assertEqual(a5["evidence"], [])
        self.assertIsNone(report["radar"])
        self.assertTrue(report["fragment_notice"])


class TemplateFallbackTests(unittest.TestCase):
    def _build(self, judge: dict) -> dict:
        return build_template_report(
            report_id="r-1",
            session_id="s-1",
            topic="小数的意义",
            transcript=_TRANSCRIPT,
            blayer=_BLAYER,
            segmentation=_SEGMENTATION,
            judge=judge,
        )

    def test_full_score_template_passes_validators(self) -> None:
        report = self._build(_judge())
        self.assertEqual(validate_report(report), [])
        self.assertTrue(report["data_quality"]["fallback_used"])

    def test_partial_score_template_passes_validators(self) -> None:
        judge = _judge(
            scores={"A1": 4.0, "A2": 3.0, "A3": None, "A4": 4.0, "A5": None},
            applicability={
                "A1": "可观察",
                "A2": "可观察",
                "A3": "未覆盖",
                "A4": "可观察",
                "A5": "未覆盖",
            },
            status="部分评分",
        )
        report = self._build(judge)
        self.assertEqual(validate_report(report), [])
        self.assertIsNone(report["radar"])

    def test_knowledge_redline_becomes_the_focus(self) -> None:
        judge = _judge(
            knowledge_flags=[
                {
                    "severity": "红线",
                    "quote": "0.5比0.50小",
                    "issue": "小数大小比较结论相反",
                    "needs_audio_review": True,
                }
            ]
        )
        report = self._build(judge)
        self.assertEqual(validate_report(report), [])
        self.assertEqual(report["focus"]["dim"], "A2")
        self.assertTrue(report["content_page"]["knowledge_cards"])
        self.assertGreaterEqual(report["data_quality"]["needs_audio_review_n"], 1)


class PromptAssetTests(unittest.TestCase):
    def test_judge_system_prompt_carries_calibration_anchors(self) -> None:
        """锚点丢了 judge 会失去尺度、分数系统性虚高，所以这条必须由测试守着。"""
        prompt = load_judge_system_prompt()
        self.assertIn("A 层评分校准锚", prompt)
        self.assertIn("BEGIN:distribution", prompt)
        self.assertIn("为什么不能更高", prompt)

    def test_judge_user_template_has_no_unfilled_placeholders(self) -> None:
        rendered = _render_judge_user(
            {
                "session": {"topic": "小数的意义", "duration_min": 12.1, "fragment_mode": False},
                "blayer": {
                    "speech_ratio": 0.81,
                    "cpm": 238,
                    "cpm_valid": True,
                    "long_pause_3s_n": 4,
                    "max_silence_s": 28.0,
                    "low_conf_n": 0,
                    "filler_top5": [["就是", 20]],
                },
                "stage_segments": _SEGMENTATION["segments"],
                "transcript": [
                    {"start": 0.0, "end": 12.0, "text": "同学们好", "low_conf": False},
                    {"start": 12.0, "end": 20.0, "text": "一分米是五点一米", "low_conf": True},
                ],
                "user_events": [],
                "reference": {"knowledge_points": []},
            }
        )
        self.assertNotRegex(rendered, r"\{\{[a-z_]+\}\}")
        self.assertIn("“就是”20次", rendered)
        self.assertIn("〔存疑〕", rendered)


class ValidatorGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.report = json.loads(MOCK_REPORT.read_text(encoding="utf-8"))

    def _errors(self, mutate) -> list[str]:
        report = deepcopy(self.report)
        mutate(report)
        return validate_report(report)

    def test_numbers_in_conclusion_are_rejected(self) -> None:
        def mutate(report: dict) -> None:
            report["headline"]["conclusion"] = "整体不错，但你讲了12分06秒，超出考场上限需要压缩。"

        self.assertTrue(
            any("conclusion 不得出现数字" in error for error in self._errors(mutate))
        )

    def test_unknown_metric_key_is_rejected(self) -> None:
        def mutate(report: dict) -> None:
            report["sound_page"]["metrics"][1]["key"] = "eye_contact"

        self.assertTrue(
            any("未知的指标 key" in error for error in self._errors(mutate))
        )

    def test_visual_drill_is_rejected_in_audio_only_build(self) -> None:
        def mutate(report: dict) -> None:
            report["focus"]["drill"] = "对着镜子练手势，每天3分钟，直到动作自然。"

        self.assertTrue(
            any("画面类练法" in error for error in self._errors(mutate))
        )

    def test_vague_drill_is_rejected(self) -> None:
        def mutate(report: dict) -> None:
            report["focus"]["drill"] = "下次讲得再自然一些，让整体节奏更舒服些。"

        self.assertTrue(
            any("缺少次数/时长/验收标准" in error for error in self._errors(mutate))
        )

    def test_missing_suggestion_dim_is_rejected(self) -> None:
        def mutate(report: dict) -> None:
            report["focus"].pop("dim")

        self.assertTrue(
            any("'dim' is a required property" in error for error in self._errors(mutate))
        )

    def test_duplicate_suggestion_ids_are_rejected(self) -> None:
        def mutate(report: dict) -> None:
            report["suggestions"][0]["id"] = report["focus"]["id"]

        self.assertTrue(
            any("id 重复" in error for error in self._errors(mutate))
        )

    def test_metric_headline_repeating_the_label_is_rejected(self) -> None:
        def mutate(report: dict) -> None:
            metric = report["sound_page"]["metrics"][1]
            metric["headline"] = metric["label"]

        self.assertTrue(
            any("未给出人话结论" in error for error in self._errors(mutate))
        )

    def test_borrowable_card_must_keep_the_never_scored_note(self) -> None:
        def mutate(report: dict) -> None:
            report["content_page"]["borrowable_cards"][0]["source_note"] = "参照·常见处理"

        self.assertTrue(
            any("永不计分" in error for error in self._errors(mutate))
        )

    def test_partial_score_must_not_draw_a_radar(self) -> None:
        def mutate(report: dict) -> None:
            report["score_status"] = "部分评分"

        self.assertTrue(
            any("部分评分不得输出完整雷达" in error for error in self._errors(mutate))
        )


if __name__ == "__main__":
    unittest.main()
