from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from server.pipeline import orchestrator


DDL = """
CREATE TABLE sessions(
  id TEXT PRIMARY KEY, state TEXT, duration_s REAL,
  topic_id TEXT, topic TEXT, fragment_mode INTEGER DEFAULT 0
);
CREATE TABLE pipeline_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, stage TEXT,
  status TEXT, started_at TEXT, ended_at TEXT, error TEXT
);
CREATE TABLE artifacts(
  session_id TEXT, kind TEXT, payload TEXT, PRIMARY KEY(session_id, kind)
);
CREATE TABLE reports(
  id TEXT PRIMARY KEY, session_id TEXT, report_json TEXT,
  ref_score REAL, ref_band TEXT, score_status TEXT, created_at TEXT
);
"""


class OrchestratorTests(unittest.TestCase):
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

    def _create_session(self) -> str:
        sid = uuid.uuid4().hex[:12]
        with self._get_conn() as connection:
            connection.execute(
                "INSERT INTO sessions(id,state,topic_id,topic) VALUES(?,?,?,?)",
                (sid, "processing", "topic-1", "测试课题"),
            )
        return sid

    @staticmethod
    def _analysis_result(**kwargs):
        for stage in ("acoustic", "segmenter", "judge", "patterns", "report"):
            kwargs["stage_event"]("start", stage)
            kwargs["stage_event"]("done", stage)
        return {
            "report_id": "report-test",
            "report": {"score_status": "完整评分"},
            "ref_score": 80.0,
            "ref_band": "B",
            "fragment_mode": False,
            "artifacts": {},
        }

    @staticmethod
    async def _events(sid: str) -> list[dict[str, str]]:
        return [event async for event in orchestrator.progress_stream(sid)]

    def test_real_asr_stage_persists_transcript_and_completes(self) -> None:
        sid = self._create_session()
        transcript = {
            "duration_s": 3.5,
            "text": "测试",
            "segments": [],
            "artifacts": {"textgrid": "a.TextGrid", "srt": "a.srt"},
        }
        with (
            patch.object(orchestrator, "get_conn", side_effect=self._get_conn),
            patch.object(orchestrator, "SESSIONS_DIR", self.root / "sessions"),
            patch.object(orchestrator, "transcribe", return_value=transcript),
            patch.object(
                orchestrator,
                "run_analysis_pipeline",
                side_effect=self._analysis_result,
            ),
        ):
            orchestrator.run_pipeline(sid, "audio.webm")
            events = asyncio.run(self._events(sid))
            replayed_events = asyncio.run(self._events(sid))

        event_names = [item["event"] for item in events]
        self.assertEqual(event_names[0:2], ["stage_started", "stage_done"])
        self.assertEqual(events[0]["data"], "asr")
        self.assertEqual(event_names[-1], "done")
        self.assertEqual(replayed_events, events)
        persisted = json.loads(
            (self.root / "sessions" / sid / "transcript.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(persisted["text"], "测试")
        with self._get_conn() as connection:
            session = connection.execute(
                "SELECT state,duration_s FROM sessions WHERE id=?", (sid,)
            ).fetchone()
            artifact = connection.execute(
                "SELECT payload FROM artifacts WHERE session_id=? AND kind='transcript'",
                (sid,),
            ).fetchone()
        self.assertEqual(session["state"], "done")
        self.assertEqual(session["duration_s"], 3.5)
        self.assertEqual(json.loads(artifact["payload"])["textgrid"], "a.TextGrid")

    def test_asr_failure_is_reported_and_ends_stream(self) -> None:
        sid = self._create_session()
        with (
            patch.object(orchestrator, "get_conn", side_effect=self._get_conn),
            patch.object(orchestrator, "SESSIONS_DIR", self.root / "sessions"),
            patch.object(
                orchestrator,
                "transcribe",
                side_effect=RuntimeError("model unavailable"),
            ),
        ):
            orchestrator.run_pipeline(sid, "audio.webm")
            events = asyncio.run(self._events(sid))

        self.assertEqual(events[-1]["event"], "pipeline_failed")
        error = json.loads(events[-1]["data"])
        self.assertEqual(error["stage"], "asr")
        self.assertIn("model unavailable", error["message"])
        with self._get_conn() as connection:
            session = connection.execute(
                "SELECT state FROM sessions WHERE id=?", (sid,)
            ).fetchone()
        self.assertEqual(session["state"], "failed")


if __name__ == "__main__":
    unittest.main()
