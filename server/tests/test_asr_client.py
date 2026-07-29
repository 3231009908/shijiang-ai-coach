from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from server.pipeline.asr_client import (
    AsrExecutionError,
    _aliyun_transcription_to_common,
    _funasr_openai_to_common,
    _normalise_result,
    _read_single_result,
    _run_managed_command,
    _stage_audio,
    _transcribe_aliyun_fun_asr,
    _transcribe_funasr_openai,
    _transcribe_local_cli,
    _transcribe_routed,
    shutdown_local_asr,
    startup_local_asr,
)


class NormaliseResultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = {
            "provider": "fireredasr2s",
            "transport": "local_cli",
            "low_conf_threshold": 0.90,
        }

    def test_normalises_firered_milliseconds_and_threshold(self) -> None:
        result = _normalise_result(
            {
                "text": "第一句第二句",
                "dur_s": 2.0,
                "sentences": [
                    {
                        "start_ms": 1000,
                        "end_ms": 1800,
                        "text": "第二句",
                        "asr_confidence": 0.899,
                    },
                    {
                        "start_ms": 100,
                        "end_ms": 900,
                        "text": "第一句",
                        "asr_confidence": 0.90,
                    },
                ],
                "vad_segments_ms": [[100, 900], [1000, 1800]],
                "words": [{"start_ms": 100, "end_ms": 200, "text": "第"}],
            },
            self.config,
            {"textgrid": "result.TextGrid"},
        )

        self.assertEqual([item["start"] for item in result["segments"]], [0.1, 1.0])
        self.assertFalse(result["segments"][0]["low_conf"])
        self.assertTrue(result["segments"][1]["low_conf"])
        self.assertEqual(result["vad_segments"], [[0.1, 0.9], [1.0, 1.8]])
        self.assertEqual(result["words"][0]["end"], 0.2)
        self.assertEqual(result["artifacts"]["textgrid"], "result.TextGrid")

    def test_missing_confidence_is_conservatively_low_conf(self) -> None:
        result = _normalise_result(
            {"segments": [{"start": 0, "end": 1, "text": "测试"}]},
            self.config,
            {},
        )
        self.assertIsNone(result["segments"][0]["conf"])
        self.assertTrue(result["segments"][0]["low_conf"])

    def test_clamps_sub_millisecond_firered_end_rounding(self) -> None:
        result = _normalise_result(
            {
                "dur_s": 9.9995625,
                "sentences": [
                    {
                        "start_ms": 7740,
                        "end_ms": 10000,
                        "text": "测试",
                        "asr_confidence": 0.99,
                    }
                ],
                "vad_segments_ms": [[7740, 10000]],
                "words": [
                    {"start_ms": 9900, "end_ms": 10000, "text": "试"}
                ],
            },
            self.config,
            {},
        )
        self.assertEqual(result["segments"][0]["end"], 9.9995625)
        self.assertEqual(result["vad_segments"][0][1], 9.9995625)
        self.assertEqual(result["words"][0]["end"], 9.9995625)

    def test_rejects_material_timestamp_overrun(self) -> None:
        with self.assertRaises(AsrExecutionError):
            _normalise_result(
                {
                    "dur_s": 1.0,
                    "segments": [
                        {"start": 0, "end": 1.1, "text": "invalid", "conf": 0.9}
                    ],
                },
                self.config,
                {},
            )

    def test_rejects_invalid_segment_time(self) -> None:
        with self.assertRaises(AsrExecutionError):
            _normalise_result(
                {
                    "segments": [
                        {"start": 2, "end": 1, "text": "invalid", "conf": 0.9}
                    ]
                },
                self.config,
                {},
            )


class LocalCliTests(unittest.TestCase):
    def test_shutdown_terminates_active_managed_process(self) -> None:
        result: dict[str, subprocess.CompletedProcess[str]] = {}

        def run_child() -> None:
            result["completed"] = _run_managed_command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=Path.cwd(),
                timeout=35,
            )

        thread = threading.Thread(target=run_child)
        thread.start()
        deadline = time.monotonic() + 5
        while "completed" not in result and time.monotonic() < deadline:
            # Give _run_managed_command time to register its Popen handle.
            from server.pipeline import asr_client

            with asr_client._ACTIVE_PROCESSES_LOCK:
                if asr_client._ACTIVE_PROCESSES:
                    break
            time.sleep(0.01)
        shutdown_local_asr(timeout_s=1)
        thread.join(timeout=5)
        startup_local_asr()

        self.assertFalse(thread.is_alive())
        self.assertIn("completed", result)
        self.assertNotEqual(result["completed"].returncode, 0)

    def test_webm_is_transcoded_to_expected_wav_without_moving_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            source = root / "lecture.webm"
            source.write_bytes(b"webm")
            input_dir = root / "input"
            input_dir.mkdir()
            ffmpeg = root / "ffmpeg.exe"
            ffmpeg.write_bytes(b"")
            commands: list[list[str]] = []

            def fake_ffmpeg(command, **kwargs):
                commands.append(command)
                Path(command[-1]).write_bytes(b"wav")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch(
                "server.pipeline.asr_client.subprocess.run",
                side_effect=fake_ffmpeg,
            ):
                staged = _stage_audio(
                    source,
                    input_dir,
                    ffmpeg,
                    {
                        "audio": {
                            "target_sample_rate": 16000,
                            "channels": 1,
                            "convert_timeout_seconds": 30,
                        }
                    },
                )

            self.assertEqual(source.read_bytes(), b"webm")
            self.assertEqual(staged.name, "audio.wav")
            self.assertEqual(staged.read_bytes(), b"wav")
            self.assertIn("-ar", commands[0])
            self.assertEqual(commands[0][commands[0].index("-ar") + 1], "16000")
            self.assertEqual(commands[0][commands[0].index("-ac") + 1], "1")
            self.assertIn("pcm_s16le", commands[0])

    def test_isolated_job_uses_same_cli_entrypoint_and_keeps_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            project_dir = root / "FireRedASR2S"
            project_dir.mkdir()
            python_executable = root / "python.exe"
            python_executable.write_bytes(b"")
            script = project_dir / "prepare_audio_batch.py"
            script.write_text("", encoding="utf-8")
            ffmpeg = root / "ffmpeg.exe"
            ffmpeg.write_bytes(b"")
            asr_model_dir = root / "asr-model"
            vad_model_dir = root / "vad-model"
            asr_model_dir.mkdir()
            vad_model_dir.mkdir()
            source = root / "session" / "lecture.wav"
            source.parent.mkdir()
            source.write_bytes(b"original audio")

            config = {
                "provider": "fireredasr2s",
                "transport": "local_cli",
                "timeout_seconds": 10,
                "low_conf_threshold": 0.90,
                "local_cli": {
                    "project_dir": str(project_dir),
                    "python_executable": str(python_executable),
                    "script": str(script),
                    "ffmpeg": str(ffmpeg),
                    "asr_model_dir": str(asr_model_dir),
                    "vad_model_dir": str(vad_model_dir),
                },
            }
            commands: list[list[str]] = []

            def fake_run(command, **kwargs):
                commands.append(command)
                result_dir = Path(command[command.index("--result-dir") + 1])
                output_dir = Path(command[command.index("--output-dir") + 1])
                (result_dir / "asr_tg").mkdir(parents=True)
                (result_dir / "asr_srt").mkdir(parents=True)
                (output_dir / "history").mkdir(parents=True)
                (result_dir / "asr_tg" / "audio.TextGrid").write_text(
                    "fixture", encoding="utf-8"
                )
                (result_dir / "asr_srt" / "audio.srt").write_text(
                    "fixture", encoding="utf-8"
                )
                (output_dir / "history" / "audio.wav").write_bytes(b"16k")
                payload = {
                    "uttid": "audio",
                    "text": "测试",
                    "dur_s": 1.0,
                    "sentences": [
                        {
                            "start_ms": 0,
                            "end_ms": 1000,
                            "text": "测试",
                            "asr_confidence": 0.95,
                        }
                    ],
                    "words": [],
                    "vad_segments_ms": [[0, 1000]],
                }
                (result_dir / "result.jsonl").write_text(
                    json.dumps(payload, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, "ok", "")

            with patch(
                "server.pipeline.asr_client._run_managed_command",
                side_effect=fake_run,
            ):
                result = _transcribe_local_cli(source, config)

            self.assertEqual(source.read_bytes(), b"original audio")
            self.assertEqual(result["text"], "测试")
            self.assertEqual(result["segments"][0]["start"], 0.0)
            self.assertEqual(commands[0][0], str(python_executable.resolve()))
            self.assertEqual(commands[0][1], str(script.resolve()))
            self.assertNotEqual(
                Path(commands[0][commands[0].index("--input-dir") + 1]),
                source.parent,
            )
            self.assertTrue(Path(result["artifacts"]["textgrid"]).is_file())

    def test_result_reader_selects_expected_utterance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            result_file = Path(temporary_dir) / "result.jsonl"
            result_file.write_text(
                "\n".join(
                    [
                        json.dumps({"uttid": "other", "text": "A"}),
                        json.dumps({"uttid": "audio", "text": "B"}),
                    ]
                ),
                encoding="utf-8",
            )
            self.assertEqual(_read_single_result(result_file, "audio")["text"], "B")

    def test_result_reader_rejects_single_mismatched_utterance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            result_file = Path(temporary_dir) / "result.jsonl"
            result_file.write_text(
                json.dumps({"uttid": "wrong", "text": "A"}),
                encoding="utf-8",
            )
            with self.assertRaises(AsrExecutionError):
                _read_single_result(result_file, "audio")


class RoutedBackendTests(unittest.TestCase):
    def test_local_funasr_verbose_json_is_normalised(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/audio/transcriptions")
            return httpx.Response(
                200,
                json={
                    "text": "同学们好",
                    "duration": 1.2,
                    "segments": [
                        {"start": 0.1, "end": 1.2, "text": "同学们好"}
                    ],
                    "words": [
                        {"start": 0.1, "end": 0.4, "word": "同学们"}
                    ],
                },
            )

        with tempfile.TemporaryDirectory() as temporary_dir:
            source = Path(temporary_dir) / "lecture.webm"
            source.write_bytes(b"audio")
            result = _transcribe_funasr_openai(
                source,
                {
                    "_backend_name": "local_funasr",
                    "base_url": "http://127.0.0.1:8001/v1",
                    "model": "fun-asr-nano",
                },
                transport=httpx.MockTransport(handler),
            )

        self.assertEqual(result["provider"], "local_funasr")
        self.assertEqual(result["transport"], "funasr_openai")
        self.assertEqual(result["segments"][0]["start"], 0.1)
        self.assertEqual(result["words"][0]["text"], "同学们")

    def test_sentence_info_milliseconds_are_converted(self) -> None:
        common = _funasr_openai_to_common(
            {
                "text": "测试",
                "duration": 1.5,
                "sentence_info": [{"start": 100, "end": 1500, "text": "测试"}],
            }
        )
        self.assertEqual(common["segments"][0]["start"], 0.1)
        self.assertEqual(common["segments"][0]["end"], 1.5)

    def test_routing_falls_back_after_local_error(self) -> None:
        expected = {
            "text": "云端结果",
            "duration_s": 1.0,
            "segments": [],
            "words": [],
            "vad_segments": [],
            "artifacts": {},
        }
        with patch(
            "server.pipeline.asr_client._transcribe_funasr_openai",
            side_effect=AsrExecutionError("local unavailable"),
        ), patch(
            "server.pipeline.asr_client._transcribe_aliyun_fun_asr",
            return_value=expected,
        ) as cloud:
            result = _transcribe_routed(
                Path("lecture.wav"),
                {
                    "routing": {"order": ["local", "cloud"]},
                    "backends": {
                        "local": {"type": "funasr_openai"},
                        "cloud": {"type": "aliyun_fun_asr"},
                    },
                },
                {
                    "local": {"type": "funasr_openai"},
                    "cloud": {"type": "aliyun_fun_asr"},
                },
            )
        self.assertEqual(result["text"], "云端结果")
        cloud.assert_called_once()

    def test_aliyun_result_preserves_sentence_and_word_timestamps(self) -> None:
        common = _aliyun_transcription_to_common(
            {
                "properties": {"original_duration_in_milliseconds": 2000},
                "transcripts": [
                    {
                        "text": "你好。",
                        "sentences": [
                            {
                                "begin_time": 100,
                                "end_time": 1800,
                                "text": "你好。",
                                "words": [
                                    {
                                        "begin_time": 100,
                                        "end_time": 800,
                                        "text": "你好",
                                        "punctuation": "。",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        self.assertEqual(common["duration_s"], 2.0)
        self.assertEqual(common["segments"][0]["start_ms"], 100.0)
        self.assertEqual(common["words"][0]["text"], "你好。")

    def test_aliyun_local_file_upload_submit_poll_and_download(self) -> None:
        calls: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.host == "dashscope.example" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "policy": "policy",
                            "signature": "signature",
                            "upload_dir": "dashscope-instant/test",
                            "upload_host": "https://upload.example",
                            "max_file_size_mb": "100",
                            "oss_access_key_id": "temporary-id",
                            "x_oss_object_acl": "private",
                            "x_oss_forbid_overwrite": "true",
                        }
                    },
                )
            if request.url.host == "upload.example":
                return httpx.Response(200)
            if request.url.path.endswith("/services/audio/asr/transcription"):
                self.assertEqual(
                    request.headers["x-dashscope-ossresourceresolve"], "enable"
                )
                return httpx.Response(
                    200,
                    json={"output": {"task_id": "task-1", "task_status": "PENDING"}},
                )
            if request.url.path.endswith("/tasks/task-1"):
                return httpx.Response(
                    200,
                    json={
                        "output": {
                            "task_id": "task-1",
                            "task_status": "SUCCEEDED",
                            "results": [
                                {
                                    "subtask_status": "SUCCEEDED",
                                    "transcription_url": "https://result.example/one.json",
                                }
                            ],
                        }
                    },
                )
            if request.url.host == "result.example":
                return httpx.Response(
                    200,
                    json={
                        "properties": {
                            "original_duration_in_milliseconds": 1000
                        },
                        "transcripts": [
                            {
                                "text": "测试。",
                                "sentences": [
                                    {
                                        "begin_time": 0,
                                        "end_time": 1000,
                                        "text": "测试。",
                                        "words": [],
                                    }
                                ],
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as temporary_dir:
            source = Path(temporary_dir) / "lecture.webm"
            source.write_bytes(b"audio")
            result = _transcribe_aliyun_fun_asr(
                source,
                {
                    "_backend_name": "cloud",
                    "api_key": "test-secret",
                    "base_url": "https://workspace.example/api/v1",
                    "upload_policy_url": "https://dashscope.example/api/v1/uploads",
                    "model": "fun-asr",
                    "poll_interval_seconds": 0.1,
                },
                transport=httpx.MockTransport(handler),
            )

        self.assertEqual(result["text"], "测试。")
        self.assertEqual(result["duration_s"], 1.0)
        self.assertEqual(result["artifacts"], {"cloud_task_id": "task-1"})
        self.assertEqual(len(calls), 5)


if __name__ == "__main__":
    unittest.main()
