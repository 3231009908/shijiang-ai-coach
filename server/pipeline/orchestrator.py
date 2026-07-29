"""Pipeline orchestration for ASR plus the real S2–S6 analysis chain."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import threading
import time
from dataclasses import dataclass, field

from ..config.settings import SESSIONS_DIR
from ..db import get_conn
from .asr_client import transcribe
from .stages import run_analysis_pipeline


logger = logging.getLogger(__name__)


@dataclass
class _ProgressState:
    events: list[str] = field(default_factory=list)
    terminal: bool = False
    updated_at: float = field(default_factory=time.monotonic)


_progress: dict[str, _ProgressState] = {}
_progress_lock = threading.Lock()

def _emit(sid: str, event: str) -> None:
    kind = event.partition(":")[0]
    with _progress_lock:
        state = _progress.setdefault(sid, _ProgressState())
        state.events.append(event)
        state.terminal = state.terminal or kind in {"done", "pipeline_failed"}
        state.updated_at = time.monotonic()
        _prune_progress_locked(sid)


def _reset_progress(sid: str) -> None:
    with _progress_lock:
        _progress[sid] = _ProgressState()
        _prune_progress_locked(sid)


def _prune_progress_locked(current_sid: str) -> None:
    """Keep terminal replay logs bounded; caller must hold _progress_lock."""

    if len(_progress) <= 256:
        return
    completed = sorted(
        (
            (key, state.updated_at)
            for key, state in _progress.items()
            if key != current_sid and state.terminal
        ),
        key=lambda item: item[1],
    )
    for key, _ in completed[: len(_progress) - 256]:
        _progress.pop(key, None)


def _start_stage(sid: str, stage: str) -> int:
    now = datetime.datetime.now().isoformat()
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO pipeline_runs(session_id,stage,status,started_at) "
            "VALUES(?,?,?,?)",
            (sid, stage, "running", now),
        )
        run_id = int(cursor.lastrowid)
    _emit(sid, f"stage_started:{stage}")
    return run_id


def _finish_stage(run_id: int, sid: str, stage: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE pipeline_runs SET status='done', ended_at=? WHERE id=?",
            (datetime.datetime.now().isoformat(), run_id),
        )
    _emit(sid, f"stage_done:{stage}")


def _fail_stage(run_id: int | None, sid: str, stage: str, exc: Exception) -> None:
    message = str(exc) or exc.__class__.__name__
    error_payload = {
        "stage": stage,
        "message": message,
        "type": exc.__class__.__name__,
    }
    try:
        with get_conn() as conn:
            if run_id is not None:
                conn.execute(
                    "UPDATE pipeline_runs SET status='failed', ended_at=?, error=? "
                    "WHERE id=?",
                    (datetime.datetime.now().isoformat(), message, run_id),
                )
            conn.execute("UPDATE sessions SET state='failed' WHERE id=?", (sid,))
    except Exception:  # noqa: BLE001 - failure reporting must still reach SSE
        logger.exception("Could not persist pipeline failure for session %s", sid)
    try:
        session_dir = SESSIONS_DIR / sid
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "pipeline_error.json").write_text(
            json.dumps(error_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001 - failure reporting must still reach SSE
        logger.exception("Could not write pipeline_error.json for session %s", sid)
    _emit(sid, f"pipeline_failed:{json.dumps(error_payload, ensure_ascii=False)}")


def run_pipeline(sid: str, audio_path: str) -> None:
    """Start the session pipeline in a background thread."""

    _reset_progress(sid)

    def _run() -> None:
        stage = "asr"
        run_id: int | None = None
        try:
            run_id = _start_stage(sid, stage)
            transcript = transcribe(audio_path)
            session_dir = SESSIONS_DIR / sid
            session_dir.mkdir(parents=True, exist_ok=True)
            transcript_path = session_dir / "transcript.json"
            transcript_path.write_text(
                json.dumps(transcript, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            with get_conn() as conn:
                conn.execute(
                    "UPDATE sessions SET duration_s=? WHERE id=?",
                    (transcript["duration_s"], sid),
                )
                conn.execute(
                    "INSERT INTO artifacts(session_id,kind,payload) VALUES(?,?,?) "
                    "ON CONFLICT(session_id,kind) DO UPDATE SET payload=excluded.payload",
                    (
                        sid,
                        "transcript",
                        json.dumps(
                            {
                                "path": str(transcript_path),
                                "textgrid": transcript["artifacts"].get("textgrid"),
                                "srt": transcript["artifacts"].get("srt"),
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
            _finish_stage(run_id, sid, stage)
            run_id = None

            with get_conn() as conn:
                session = conn.execute(
                    "SELECT topic_id,topic,fragment_mode FROM sessions WHERE id=?",
                    (sid,),
                ).fetchone()
            if session is None:
                raise RuntimeError("分析开始前会话已不存在")
            user_events_path = session_dir / "user_events.json"
            user_events = (
                json.loads(user_events_path.read_text(encoding="utf-8"))
                if user_events_path.is_file()
                else []
            )

            def stage_event(action: str, next_stage: str) -> None:
                nonlocal stage, run_id
                if action == "start":
                    stage = next_stage
                    run_id = _start_stage(sid, next_stage)
                elif action == "done":
                    if run_id is None or stage != next_stage:
                        raise RuntimeError(f"管线阶段事件顺序无效：{next_stage}")
                    _finish_stage(run_id, sid, next_stage)
                    run_id = None

            result = run_analysis_pipeline(
                session_id=sid,
                topic=session["topic"],
                topic_id=session["topic_id"],
                transcript=transcript,
                output_dir=session_dir,
                user_events=user_events,
                fragment_mode=True if session["fragment_mode"] else None,
                stage_event=stage_event,
            )
            report = result["report"]
            report_id = result["report_id"]
            with get_conn() as conn:
                for kind, artifact_path in result["artifacts"].items():
                    conn.execute(
                        "INSERT INTO artifacts(session_id,kind,payload) VALUES(?,?,?) "
                        "ON CONFLICT(session_id,kind) DO UPDATE "
                        "SET payload=excluded.payload",
                        (
                            sid,
                            kind,
                            json.dumps(
                                {"path": artifact_path}, ensure_ascii=False
                            ),
                        ),
                    )
                conn.execute(
                    "INSERT INTO reports("
                    "id,session_id,report_json,ref_score,ref_band,"
                    "score_status,created_at"
                    ") VALUES(?,?,?,?,?,?,?)",
                    (
                        report_id,
                        sid,
                        json.dumps(report, ensure_ascii=False),
                        result["ref_score"],
                        result["ref_band"],
                        report["score_status"],
                        datetime.datetime.now().isoformat(),
                    ),
                )
                conn.execute(
                    "UPDATE sessions SET state='done',fragment_mode=? WHERE id=?",
                    (int(result["fragment_mode"]), sid),
                )
            _emit(sid, f"done:{report_id}")
        except Exception as exc:  # noqa: BLE001 - boundary records every failure
            _fail_stage(run_id, sid, stage, exc)

    threading.Thread(target=_run, daemon=True, name=f"pipeline-{sid}").start()


async def progress_stream(sid: str):
    """Replay progress to every subscriber and keep long ASR connections alive."""

    _restore_terminal_progress(sid)
    cursor = 0
    last_heartbeat = time.monotonic()
    while True:
        with _progress_lock:
            state = _progress.setdefault(sid, _ProgressState())
            pending = state.events[cursor:]
            terminal = state.terminal
        if pending:
            for event in pending:
                kind, _, payload = event.partition(":")
                yield {"event": kind, "data": payload}
                cursor += 1
            if terminal:
                return
            continue
        if terminal:
            return
        if time.monotonic() - last_heartbeat >= 15:
            yield {"event": "heartbeat", "data": ""}
            last_heartbeat = time.monotonic()
        await asyncio.sleep(0.25)


def _restore_terminal_progress(sid: str) -> None:
    """Rebuild done/failed events after an SSE reconnect or server restart."""

    with _progress_lock:
        if sid in _progress and _progress[sid].events:
            return
    with get_conn() as conn:
        session = conn.execute("SELECT state FROM sessions WHERE id=?", (sid,)).fetchone()
        if session is None:
            _emit(
                sid,
                "pipeline_failed:"
                + json.dumps(
                    {"stage": "session", "message": "会话不存在", "type": "NotFound"},
                    ensure_ascii=False,
                ),
            )
            return
        if session["state"] == "done":
            report = conn.execute(
                "SELECT id FROM reports WHERE session_id=? ORDER BY created_at DESC LIMIT 1",
                (sid,),
            ).fetchone()
            if report is not None:
                _emit(sid, f"done:{report['id']}")
        elif session["state"] == "failed":
            failed_run = conn.execute(
                "SELECT stage,error FROM pipeline_runs "
                "WHERE session_id=? AND status='failed' ORDER BY id DESC LIMIT 1",
                (sid,),
            ).fetchone()
            _emit(
                sid,
                "pipeline_failed:"
                + json.dumps(
                    {
                        "stage": failed_run["stage"] if failed_run else "pipeline",
                        "message": (
                            failed_run["error"] if failed_run else "处理失败，请重新提交"
                        ),
                        "type": "PipelineError",
                    },
                    ensure_ascii=False,
                ),
            )
