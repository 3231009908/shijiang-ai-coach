from __future__ import annotations

import json
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path

import httpx

from engine.report.validators import validate_report
from server.pipeline.llm_client import LLMClient
from server.pipeline.stages import (
    aggregate_judges,
    analyze_transcript,
    parse_timestamped_transcript,
    run_analysis_pipeline,
)


def _judge_fixture(score: float = 4.0) -> dict:
    evidence = {
        dim: [
            {
                "quote": f"{dim}证据",
                "t_start": 1.0,
                "t_end": 1.5,
                "comment": f"{dim}已观察",
                "asr_reliability": "高",
                "needs_audio_review": False,
            }
        ]
        for dim in ("A1", "A2", "A3", "A4", "A5")
    }
    return {
        "schema_version": "1.0",
        "score_status": "完整评分",
        "pre_checks": {
            "knowledge_scan": "核对了开场问候与讲解顺序中的表述，未发现定义、公式或单位冲突。",
            "interaction_scan": "提问 2 次，复述学生回答要点 1 次，无自问自答。",
            "homework_slots": {
                "action": True,
                "object": True,
                "output": False,
                "check": False,
            },
            "high_score_justification": "无",
        },
        "A_scores": {dim: score for dim in evidence},
        "applicability": {dim: "可观察" for dim in evidence},
        "evidence": evidence,
        "error_patterns": [],
        "knowledge_flags": [],
        "stage_quality": [
            {"stage": "开场", "one_line": "问候清楚"},
            {"stage": "新授", "one_line": "讲解顺序清楚"},
        ],
        "confidence": "高",
    }


class _FakeClient:
    def __init__(self) -> None:
        self.config = {
            "models": {
                "segmenter": "fake",
                "judge": "fake",
                "report": "fake",
            },
            "segmenter": {"max_retries": 0},
            "judge": {
                "n_judges": 3,
                "max_retries": 0,
                "temperature": 0,
            },
            "report": {"max_regenerations": 0, "temperature": 0},
        }
        self.calls: list[str] = []
        self.lock = threading.Lock()

    def complete_json(self, role: str, **_: object) -> dict:
        with self.lock:
            self.calls.append(role)
        if role == "segmenter":
            return {
                "schema_version": "1.0",
                "segments": [
                    {"stage": "开场", "start": 0.0, "end": 1.0},
                    {"stage": "新授", "start": 1.0, "end": 5.0},
                ],
                "fragment_detected": False,
            }
        if role == "judge":
            return deepcopy(_judge_fixture())
        # Force the documented deterministic report fallback.
        return {"invalid": True}


class TranscriptAndAggregationTests(unittest.TestCase):
    def test_timestamped_transcript_and_other_span_recalculation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "sample.txt"
            path.write_text(
                "[0.0-1.0] 同学们好\n"
                "[2.0-3.0] [存疑] 调整设备\n"
                "[4.0-6.0] 开始讲解\n",
                encoding="utf-8",
            )
            transcript = parse_timestamped_transcript(path)

        initial = analyze_transcript(transcript)
        refined = analyze_transcript(
            transcript,
            stage_segments=[
                {"stage": "其他", "start": 1.5, "end": 3.5},
                {"stage": "新授", "start": 3.5, "end": 6.0},
            ],
        )
        self.assertEqual(transcript["duration_s"], 6.0)
        self.assertTrue(transcript["segments"][1]["low_conf"])
        self.assertEqual(initial["low_conf_n"], 1)
        self.assertEqual(refined["low_conf_n"], 0)
        self.assertEqual(
            refined["excluded_other_spans"], [{"start": 1.5, "end": 3.5}]
        )

    def test_judge_scores_use_half_step_median(self) -> None:
        judges = [_judge_fixture(3.5), _judge_fixture(4.0), _judge_fixture(4.5)]
        aggregate = aggregate_judges(judges)
        self.assertEqual(aggregate["A_scores"]["A2"], 4.0)
        self.assertEqual(aggregate["score_status"], "完整评分")
        self.assertEqual(aggregate["evidence"]["A2"][0]["quote"], "A2证据")


class PipelineTests(unittest.TestCase):
    def test_full_offline_chain_uses_valid_template_fallback(self) -> None:
        transcript = {
            "duration_s": 5.0,
            "text": "同学们好今天开始讲解",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "text": "同学们好",
                    "conf": 0.98,
                    "low_conf": False,
                },
                {
                    "start": 1.5,
                    "end": 5.0,
                    "text": "今天开始讲解",
                    "conf": 0.97,
                    "low_conf": False,
                },
            ],
        }
        client = _FakeClient()
        events: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory() as temporary_dir:
            result = run_analysis_pipeline(
                session_id="offline-test",
                topic="测试课题",
                topic_id="topic-1",
                transcript=transcript,
                output_dir=temporary_dir,
                client=client,
                stage_event=lambda action, stage: events.append((action, stage)),
            )
            report_path = Path(result["artifacts"]["report"])
            manifest_path = Path(result["artifacts"]["manifest"])
            report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertTrue(result["report_fallback_used"])
        self.assertEqual(validate_report(report), [])
        self.assertTrue(manifest_path.name.endswith("pipeline_manifest.json"))
        self.assertEqual(
            events,
            [
                ("start", "acoustic"),
                ("done", "acoustic"),
                ("start", "segmenter"),
                ("done", "segmenter"),
                ("start", "judge"),
                ("done", "judge"),
                ("start", "patterns"),
                ("done", "patterns"),
                ("start", "report"),
                ("done", "report"),
            ],
        )
        self.assertEqual(client.calls.count("judge"), 3)


class LLMClientTests(unittest.TestCase):
    def test_openai_compatible_fenced_json_response(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["authorization"], "Bearer secret")
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "```json\n{\"schema_version\":\"1.0\"}\n```"
                            }
                        }
                    ]
                },
            )

        client = LLMClient(
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "secret",
                "models": {
                    "segmenter": "model",
                    "judge": "model",
                    "report": "model",
                },
            },
            transport=httpx.MockTransport(handler),
        )
        result = client.complete_json(
            "segmenter",
            system_prompt="只返回 JSON",
            user_prompt="测试",
            temperature=0,
        )
        self.assertEqual(result, {"schema_version": "1.0"})

    def test_retryable_provider_error_is_retried(self) -> None:
        attempts = 0

        def handler(_: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(503, headers={"retry-after": "0"})
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"ok":true}'}}]},
            )

        client = LLMClient(
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "secret",
                "request_retries": 1,
                "models": {
                    "segmenter": "model",
                    "judge": "model",
                    "report": "model",
                },
            },
            transport=httpx.MockTransport(handler),
        )
        result = client.complete_json(
            "report",
            system_prompt="JSON",
            user_prompt="JSON",
            temperature=0,
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(attempts, 2)

    def test_local_first_routing_falls_back_to_api(self) -> None:
        hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.host)
            if request.url.host == "localhost":
                return httpx.Response(503)
            self.assertEqual(request.headers["authorization"], "Bearer cloud-secret")
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"ok":true}'}}]},
            )

        shared_models = {
            "segmenter": "model",
            "judge": "model",
            "report": "model",
        }
        client = LLMClient(
            {
                "routing": {"order": ["local", "api"]},
                "request_retries": 0,
                "providers": {
                    "local": {
                        "base_url": "http://localhost:11434/v1",
                        "api_key": "local",
                        "models": shared_models,
                    },
                    "api": {
                        "base_url": "https://api.example.invalid/v1",
                        "api_key": "cloud-secret",
                        "models": shared_models,
                    },
                },
            },
            transport=httpx.MockTransport(handler),
        )
        result = client.complete_json(
            "judge",
            system_prompt="JSON",
            user_prompt="JSON",
            temperature=0,
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(hosts, ["localhost", "api.example.invalid"])


if __name__ == "__main__":
    unittest.main()
