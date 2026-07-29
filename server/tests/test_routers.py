from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch


def _install_framework_stubs_when_dependencies_are_unavailable() -> None:
    """Keep stdlib-only unit tests runnable before server requirements are installed."""

    if importlib.util.find_spec("fastapi") is None:
        fastapi = types.ModuleType("fastapi")

        class APIRouter:
            def __init__(self, *args, **kwargs):
                pass

            @staticmethod
            def _route(*args, **kwargs):
                return lambda function: function

            get = _route
            post = _route

        class HTTPException(Exception):
            def __init__(self, status_code: int, detail=None):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        class UploadFile:
            pass

        def parameter(default=None, *args, **kwargs):
            return default

        fastapi.APIRouter = APIRouter
        fastapi.File = parameter
        fastapi.Form = parameter
        fastapi.HTTPException = HTTPException
        fastapi.UploadFile = UploadFile

        responses = types.ModuleType("fastapi.responses")

        class FileResponse:
            def __init__(self, path, **kwargs):
                self.path = path
                self.kwargs = kwargs

        responses.FileResponse = FileResponse
        fastapi.responses = responses
        sys.modules["fastapi"] = fastapi
        sys.modules["fastapi.responses"] = responses

    if importlib.util.find_spec("sse_starlette") is None:
        package = types.ModuleType("sse_starlette")
        sse = types.ModuleType("sse_starlette.sse")

        class EventSourceResponse:
            def __init__(self, content):
                self.content = content

        sse.EventSourceResponse = EventSourceResponse
        package.sse = sse
        sys.modules["sse_starlette"] = package
        sys.modules["sse_starlette.sse"] = sse


_install_framework_stubs_when_dependencies_are_unavailable()

from fastapi import HTTPException

from server.routers import reports, sessions, topics


DDL = """
CREATE TABLE sessions(
  id TEXT PRIMARY KEY,
  state TEXT,
  audio_path TEXT
);
CREATE TABLE reports(
  id TEXT PRIMARY KEY,
  session_id TEXT,
  report_json TEXT,
  created_at TEXT
);
CREATE TABLE attributions(
  report_id TEXT,
  pin_id TEXT,
  choice TEXT,
  created_at TEXT,
  PRIMARY KEY(report_id, pin_id)
);
"""


class _DatabaseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_dir.name)
        self.db_path = self.root / "app.db"
        connection = sqlite3.connect(self.db_path)
        try:
            connection.executescript(DDL)
            connection.commit()
        finally:
            connection.close()

    def tearDown(self) -> None:
        self.temporary_dir.cleanup()

    @contextmanager
    def _get_conn(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class TopicRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_dir = tempfile.TemporaryDirectory()
        self.topic_path = Path(self.temporary_dir.name) / "topics.json"
        self.payload = {
            "version": "test-v1",
            "note": "fixture",
            "default_requirements": ["要求一", "要求二"],
            "topics": [
                {"id": "one", "title": "课题一"},
                {"id": "two", "title": "课题二"},
            ],
        }
        self.topic_path.write_text(
            json.dumps(self.payload, ensure_ascii=False), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temporary_dir.cleanup()

    def test_list_returns_complete_frontend_contract(self) -> None:
        with patch.object(topics, "_TOPICS_PATH", self.topic_path):
            result = topics.list_topics()

        self.assertEqual(result, self.payload)
        self.assertEqual(result["default_requirements"], ["要求一", "要求二"])

    def test_draw_returns_topic_and_default_requirements(self) -> None:
        with (
            patch.object(topics, "_TOPICS_PATH", self.topic_path),
            patch.object(topics.random, "choice", return_value=self.payload["topics"][1]),
        ):
            result = topics.draw_topic()

        self.assertEqual(result["topic"], self.payload["topics"][1])
        self.assertEqual(
            result["default_requirements"], self.payload["default_requirements"]
        )

    def test_empty_topic_bank_is_a_service_error(self) -> None:
        self.payload["topics"] = []
        self.topic_path.write_text(
            json.dumps(self.payload, ensure_ascii=False), encoding="utf-8"
        )

        with (
            patch.object(topics, "_TOPICS_PATH", self.topic_path),
            self.assertRaises(HTTPException) as raised,
        ):
            topics.draw_topic()

        self.assertEqual(raised.exception.status_code, 503)


class ReportRouterTests(_DatabaseTestCase):
    @staticmethod
    def _report(marker: str, *, with_pins: bool = False) -> dict:
        report = {"marker": marker, "sound_page": {"pins": []}}
        if with_pins:
            report["sound_page"]["pins"] = [
                {
                    "id": "pin-ok",
                    "attribution": {
                        "options": ["写板书", "无变体", "坏变体"],
                        "variants": {
                            "写板书": {"how": "边写边讲", "drill": "计时演练"},
                            "坏变体": {"how": "", "drill": "计时演练"},
                        },
                    },
                },
                {"id": "pin-plain"},
            ]
        return report

    def _insert_report(
        self,
        report_id: str,
        session_id: str,
        created_at: str,
        report: dict,
    ) -> None:
        with self._get_conn() as connection:
            connection.execute(
                "INSERT INTO reports(id,session_id,report_json,created_at) "
                "VALUES(?,?,?,?)",
                (
                    report_id,
                    session_id,
                    json.dumps(report, ensure_ascii=False),
                    created_at,
                ),
            )

    def _attributions(self) -> list[sqlite3.Row]:
        with self._get_conn() as connection:
            return connection.execute(
                "SELECT report_id,pin_id,choice FROM attributions "
                "ORDER BY report_id,pin_id"
            ).fetchall()

    def test_report_id_has_priority_over_same_named_session(self) -> None:
        self._insert_report(
            "shared", "session-a", "2026-01-01T00:00:00", self._report("direct")
        )
        self._insert_report(
            "other", "shared", "2026-01-02T00:00:00", self._report("session")
        )

        with patch.object(reports, "get_conn", side_effect=self._get_conn):
            result = reports.get_report("shared")

        self.assertEqual(result["marker"], "direct")

    def test_session_lookup_uses_latest_timestamp_then_id(self) -> None:
        self._insert_report(
            "report-a", "session-a", "2026-01-01T00:00:00", self._report("old")
        )
        self._insert_report(
            "report-b", "session-a", "2026-01-02T00:00:00", self._report("tie-b")
        )
        self._insert_report(
            "report-c", "session-a", "2026-01-02T00:00:00", self._report("tie-c")
        )

        with patch.object(reports, "get_conn", side_effect=self._get_conn):
            result = reports.get_report("session-a")

        self.assertEqual(result["marker"], "tie-c")

    def test_valid_attribution_is_persisted_after_validation(self) -> None:
        self._insert_report(
            "report-a",
            "session-a",
            "2026-01-01T00:00:00",
            self._report("with-pins", with_pins=True),
        )

        with patch.object(reports, "get_conn", side_effect=self._get_conn):
            result = reports.set_attribution(
                "report-a", {"pin_id": "pin-ok", "choice": "写板书"}
            )

        self.assertEqual(result["variant"]["how"], "边写边讲")
        rows = self._attributions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["choice"], "写板书")

    def test_invalid_attributions_do_not_write_rows(self) -> None:
        self._insert_report(
            "report-a",
            "session-a",
            "2026-01-01T00:00:00",
            self._report("with-pins", with_pins=True),
        )
        cases = [
            ("missing", {"pin_id": "pin-ok", "choice": "写板书"}, 404),
            ("report-a", {"pin_id": "not-there", "choice": "写板书"}, 404),
            ("report-a", {"pin_id": "pin-plain", "choice": "写板书"}, 422),
            ("report-a", {"pin_id": "pin-ok", "choice": "未允许"}, 422),
            ("report-a", {"pin_id": "pin-ok", "choice": "无变体"}, 422),
            ("report-a", {"pin_id": "pin-ok", "choice": "坏变体"}, 422),
            ("report-a", {"pin_id": "pin-ok"}, 422),
        ]

        with patch.object(reports, "get_conn", side_effect=self._get_conn):
            for rid, payload, expected_status in cases:
                with self.subTest(rid=rid, payload=payload):
                    with self.assertRaises(HTTPException) as raised:
                        reports.set_attribution(rid, payload)
                    self.assertEqual(raised.exception.status_code, expected_status)
                    self.assertEqual(self._attributions(), [])

    def test_invalid_retry_does_not_overwrite_existing_attribution(self) -> None:
        self._insert_report(
            "report-a",
            "session-a",
            "2026-01-01T00:00:00",
            self._report("with-pins", with_pins=True),
        )

        with patch.object(reports, "get_conn", side_effect=self._get_conn):
            reports.set_attribution(
                "report-a", {"pin_id": "pin-ok", "choice": "写板书"}
            )
            with self.assertRaises(HTTPException):
                reports.set_attribution(
                    "report-a", {"pin_id": "pin-ok", "choice": "无变体"}
                )

        rows = self._attributions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["choice"], "写板书")


class _FakeUpload:
    def __init__(
        self,
        filename: str,
        content_type: str | None,
        content: bytes = b"audio fixture",
    ) -> None:
        self.filename = filename
        self.content_type = content_type
        self._content = content
        self._read = False

    async def read(self, size: int) -> bytes:
        if self._read:
            return b""
        self._read = True
        return self._content


class SessionRouterTests(_DatabaseTestCase):
    SESSION_ID = "session-a"

    def setUp(self) -> None:
        super().setUp()
        with self._get_conn() as connection:
            connection.execute(
                "INSERT INTO sessions(id,state) VALUES(?,?)",
                (self.SESSION_ID, "lecture"),
            )

    def _state(self) -> sqlite3.Row:
        with self._get_conn() as connection:
            return connection.execute(
                "SELECT state,audio_path FROM sessions WHERE id=?", (self.SESSION_ID,)
            ).fetchone()

    def test_user_events_are_validated_sorted_and_normalised(self) -> None:
        raw = json.dumps(
            [
                {
                    "type": "board_writing",
                    "start": 5.0,
                    "end": 7,
                    "client_only": "discarded",
                },
                {"type": "pause", "start": 1.25},
            ]
        )

        result = sessions._normalise_user_events(raw)

        self.assertEqual(
            result,
            [
                {"type": "pause", "start": 1.25},
                {"type": "board_writing", "start": 5, "end": 7},
            ],
        )

    def test_invalid_user_events_are_rejected(self) -> None:
        cases = [
            "not-json",
            "{}",
            "[1]",
            '[{"type":"unknown","start":1}]',
            '[{"type":[],"start":1}]',
            '[{"type":"pause","start":true}]',
            '[{"type":"pause","start":-1}]',
            '[{"type":"pause","start":NaN}]',
            '[{"type":"pause","start":2,"end":1}]',
        ]

        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(HTTPException) as raised:
                sessions._normalise_user_events(raw)
            self.assertIn(raised.exception.status_code, {413, 422})

    def test_common_browser_audio_metadata_remains_supported(self) -> None:
        cases = [
            ("lecture.webm", "audio/webm;codecs=opus", ".webm"),
            ("lecture.ogg", "audio/ogg", ".ogg"),
            ("lecture.mp4", "video/mp4", ".mp4"),
            ("lecture.m4a", "audio/mp4", ".m4a"),
            ("lecture.wav", "audio/wav", ".wav"),
            ("lecture.bin", "audio/wav", ".wav"),
            ("lecture.bin", "audio/vnd.wave", ".wav"),
            ("lecture.ogg", "video/ogg", ".ogg"),
            ("lecture.webm", "application/octet-stream", ".webm"),
        ]

        for filename, content_type, expected in cases:
            with self.subTest(filename=filename, content_type=content_type):
                self.assertEqual(
                    sessions._validated_audio_suffix(filename, content_type), expected
                )

    def test_obviously_non_audio_metadata_is_rejected(self) -> None:
        cases = [
            ("lecture.exe", "audio/webm"),
            ("lecture.webm", "text/html"),
            ("lecture.zip", "application/octet-stream"),
        ]

        for filename, content_type in cases:
            with (
                self.subTest(filename=filename, content_type=content_type),
                self.assertRaises(HTTPException) as raised,
            ):
                sessions._validated_audio_suffix(filename, content_type)
            self.assertEqual(raised.exception.status_code, 415)

    def test_upload_persists_normalised_events_and_starts_pipeline(self) -> None:
        upload = _FakeUpload("lecture.bin", "audio/wav", b"RIFF fixture")
        events = json.dumps(
            [
                {"type": "board_writing", "start": 5, "end": 7},
                {"type": "pause", "start": 1.5},
            ]
        )
        run_pipeline = Mock()
        sessions_dir = self.root / "sessions"

        with (
            patch.object(sessions, "get_conn", side_effect=self._get_conn),
            patch.object(sessions, "SESSIONS_DIR", sessions_dir),
            patch.object(sessions, "run_pipeline", run_pipeline),
        ):
            result = asyncio.run(
                sessions.upload_audio(self.SESSION_ID, upload, events)
            )

        self.assertEqual(result["state"], "processing")
        state = self._state()
        self.assertEqual(state["state"], "processing")
        audio_path = Path(state["audio_path"])
        self.assertEqual(audio_path.suffix, ".wav")
        self.assertEqual(audio_path.read_bytes(), b"RIFF fixture")
        persisted_events = json.loads(
            (sessions_dir / self.SESSION_ID / "user_events.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            persisted_events,
            [
                {"type": "pause", "start": 1.5},
                {"type": "board_writing", "start": 5, "end": 7},
            ],
        )
        run_pipeline.assert_called_once_with(self.SESSION_ID, str(audio_path))

    def test_invalid_upload_metadata_does_not_reserve_session(self) -> None:
        upload = _FakeUpload("lecture.exe", "application/x-msdownload")
        run_pipeline = Mock()
        sessions_dir = self.root / "sessions"

        with (
            patch.object(sessions, "get_conn", side_effect=self._get_conn),
            patch.object(sessions, "SESSIONS_DIR", sessions_dir),
            patch.object(sessions, "run_pipeline", run_pipeline),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(sessions.upload_audio(self.SESSION_ID, upload, "[]"))

        self.assertEqual(raised.exception.status_code, 415)
        self.assertEqual(self._state()["state"], "lecture")
        self.assertFalse(sessions_dir.exists())
        run_pipeline.assert_not_called()

    def test_invalid_event_json_does_not_reserve_session(self) -> None:
        upload = _FakeUpload("lecture.webm", "audio/webm")
        run_pipeline = Mock()

        with (
            patch.object(sessions, "get_conn", side_effect=self._get_conn),
            patch.object(sessions, "SESSIONS_DIR", self.root / "sessions"),
            patch.object(sessions, "run_pipeline", run_pipeline),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(
                sessions.upload_audio(self.SESSION_ID, upload, "not-json")
            )

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(self._state()["state"], "lecture")
        run_pipeline.assert_not_called()

    def test_oversized_upload_is_rejected_and_partial_file_is_removed(self) -> None:
        upload = _FakeUpload("lecture.wav", "audio/wav", b"0123456789")
        run_pipeline = Mock()
        sessions_dir = self.root / "sessions"

        with (
            patch.object(sessions, "get_conn", side_effect=self._get_conn),
            patch.object(sessions, "SESSIONS_DIR", sessions_dir),
            patch.object(sessions, "MAX_AUDIO_BYTES", 4),
            patch.object(sessions, "run_pipeline", run_pipeline),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(sessions.upload_audio(self.SESSION_ID, upload, "[]"))

        self.assertEqual(raised.exception.status_code, 413)
        self.assertEqual(self._state()["state"], "lecture")
        self.assertEqual(list(sessions_dir.rglob("audio_raw_*")), [])
        run_pipeline.assert_not_called()


if __name__ == "__main__":
    unittest.main()
