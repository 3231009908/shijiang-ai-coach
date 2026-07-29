"""会话状态机、录音上传、音频回听与管线进度。"""
import datetime
import json
import math
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse

from ..db import get_conn
from ..pipeline.orchestrator import progress_stream, run_pipeline
from ..config.settings import SESSIONS_DIR

router = APIRouter(tags=["sessions"])
ADVANCE_TRANSITIONS = {
    "draw": {"prep"},
    "prep": {"lecture"},
}
ALLOWED_USER_EVENT_TYPES = frozenset({"board_writing", "pause"})
MAX_USER_EVENTS = 1000
MAX_USER_EVENTS_BYTES = 256 * 1024
MAX_AUDIO_BYTES = 200 * 1024 * 1024
ALLOWED_AUDIO_SUFFIXES = frozenset(
    {
        ".aac",
        ".caf",
        ".flac",
        ".m4a",
        ".mp3",
        ".mp4",
        ".mpeg",
        ".oga",
        ".ogg",
        ".opus",
        ".wav",
        ".wave",
        ".weba",
        ".webm",
    }
)
PLACEHOLDER_AUDIO_SUFFIXES = frozenset({"", ".bin", ".blob"})
MIME_SUFFIXES = {
    "application/ogg": ".ogg",
    "application/webm": ".webm",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/mp4": ".mp4",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "audio/wave": ".wav",
    "audio/webm": ".webm",
    "audio/vnd.wave": ".wav",
    "audio/x-m4a": ".m4a",
    "audio/x-pn-wav": ".wav",
    "audio/x-wav": ".wav",
    "video/mp4": ".mp4",
    "video/ogg": ".ogg",
    "video/webm": ".webm",
}
GENERIC_AUDIO_MIME_TYPES = frozenset({"", "application/octet-stream"})


def _normalise_timestamp(value, field: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=422, detail=f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise HTTPException(
            status_code=422, detail=f"{field} must be a finite non-negative number"
        )
    return int(number) if number.is_integer() else number


def _normalise_user_events(raw: str) -> list[dict]:
    if not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="user_events must be JSON text")
    try:
        raw_size = len(raw.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise HTTPException(
            status_code=422, detail="user_events contains invalid text"
        ) from exc
    if raw_size > MAX_USER_EVENTS_BYTES:
        raise HTTPException(status_code=413, detail="user_events is too large")
    try:
        events = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=422, detail="user_events must be valid JSON"
        ) from exc
    if not isinstance(events, list):
        raise HTTPException(status_code=422, detail="user_events must be an array")
    if len(events) > MAX_USER_EVENTS:
        raise HTTPException(status_code=413, detail="too many user_events")

    normalised: list[dict] = []
    for index, event in enumerate(events):
        label = f"user_events[{index}]"
        if not isinstance(event, dict):
            raise HTTPException(status_code=422, detail=f"{label} must be an object")
        event_type = event.get("type")
        if (
            not isinstance(event_type, str)
            or event_type not in ALLOWED_USER_EVENT_TYPES
        ):
            raise HTTPException(
                status_code=422, detail=f"{label}.type is not supported"
            )
        start = _normalise_timestamp(event.get("start"), f"{label}.start")
        item = {"type": event_type, "start": start}
        if "end" in event:
            end = _normalise_timestamp(event["end"], f"{label}.end")
            if end < start:
                raise HTTPException(
                    status_code=422,
                    detail=f"{label}.end must be greater than or equal to start",
                )
            item["end"] = end
        normalised.append(item)
    normalised.sort(
        key=lambda item: (
            item["start"],
            item.get("end", item["start"]),
            item["type"],
        )
    )
    return normalised


def _validated_audio_suffix(filename: str | None, content_type: str | None) -> str:
    suffix = Path(filename or "").suffix.lower()
    mime_type = (content_type or "").partition(";")[0].strip().lower()
    mime_allowed = (
        mime_type in GENERIC_AUDIO_MIME_TYPES
        or mime_type in MIME_SUFFIXES
        or mime_type.startswith("audio/")
    )
    if not mime_allowed:
        raise HTTPException(status_code=415, detail="unsupported audio content type")

    if suffix in PLACEHOLDER_AUDIO_SUFFIXES:
        inferred = MIME_SUFFIXES.get(mime_type)
        if inferred:
            return inferred
        if mime_type == "application/octet-stream":
            return ".bin"
        raise HTTPException(
            status_code=415, detail="audio filename needs a supported extension"
        )
    if suffix not in ALLOWED_AUDIO_SUFFIXES:
        raise HTTPException(status_code=415, detail="unsupported audio file extension")
    return suffix

@router.post("/sessions")
def create_session(payload: dict):
    sid = uuid.uuid4().hex[:12]
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO sessions(id,user_id,topic_id,topic,state,created_at) VALUES(?,?,?,?,?,?)",
            (sid, payload.get("user_id", "local"), payload.get("topic_id"),
             payload.get("topic", ""), "draw", datetime.datetime.now().isoformat()))
    return {"session_id": sid, "state": "draw"}

@router.post("/sessions/{sid}/advance")
def advance(sid: str, payload: dict):
    target = payload.get("to")
    if target not in {"prep", "lecture"}:
        raise HTTPException(status_code=400, detail="invalid target state")
    with get_conn() as conn:
        current = conn.execute("SELECT state FROM sessions WHERE id=?", (sid,)).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="session not found")
        if target not in ADVANCE_TRANSITIONS.get(current["state"], set()):
            raise HTTPException(
                status_code=409,
                detail=f"cannot advance from {current['state']} to {target}",
            )
        updated = conn.execute(
            "UPDATE sessions SET state=? WHERE id=? AND state=?",
            (target, sid, current["state"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="session state changed")
    return {"session_id": sid, "state": target}

@router.post("/sessions/{sid}/audio")
async def upload_audio(sid: str, file: UploadFile = File(...), user_events: str = Form("[]")):
    normalised_events = _normalise_user_events(user_events)
    suffix = _validated_audio_suffix(file.filename, file.content_type)

    with get_conn() as conn:
        reserved = conn.execute(
            "UPDATE sessions SET state='uploading' "
            "WHERE id=? AND state IN ('lecture','failed')",
            (sid,),
        )
        if reserved.rowcount != 1:
            exists = conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail="session not found")
            raise HTTPException(
                status_code=409,
                detail="session is not ready to accept audio",
            )

    dest = SESSIONS_DIR / sid
    raw = dest / f"audio_raw_{uuid.uuid4().hex[:8]}{suffix}"
    try:
        dest.mkdir(parents=True, exist_ok=True)
        total_bytes = 0
        with raw.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                total_bytes += len(chunk)
                if total_bytes > MAX_AUDIO_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="录音文件超过 200 MB，请压缩后重新上传",
                    )
                output.write(chunk)
        if raw.stat().st_size == 0:
            raw.unlink()
            raise HTTPException(status_code=400, detail="empty audio file")
        (dest / "user_events.json").write_text(
            json.dumps(
                normalised_events,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
    except Exception:
        if raw.is_file():
            raw.unlink()
        with get_conn() as conn:
            conn.execute(
                "UPDATE sessions SET state='lecture' WHERE id=? AND state='uploading'",
                (sid,),
            )
        raise

    try:
        with get_conn() as conn:
            transitioned = conn.execute(
                "UPDATE sessions SET state='processing', audio_path=? "
                "WHERE id=? AND state='uploading'",
                (str(raw), sid),
            )
            if transitioned.rowcount != 1:
                raise HTTPException(status_code=409, detail="session upload was superseded")
        run_pipeline(sid, str(raw))
    except HTTPException:
        raise
    except Exception as exc:
        try:
            with get_conn() as conn:
                conn.execute(
                    "UPDATE sessions SET state='failed' "
                    "WHERE id=? AND state IN ('uploading','processing')",
                    (sid,),
                )
        except Exception:
            pass
        raise HTTPException(status_code=500, detail="could not start pipeline") from exc
    return {"session_id": sid, "state": "processing"}

@router.get("/sessions/{sid}/progress")
async def progress(sid: str):
    return EventSourceResponse(progress_stream(sid))


@router.get("/audio/{sid}")
def get_audio(sid: str):
    with get_conn() as conn:
        row = conn.execute("SELECT audio_path FROM sessions WHERE id=?", (sid,)).fetchone()
    if row is None or not row["audio_path"]:
        raise HTTPException(status_code=404, detail="audio not found")
    audio_path = Path(row["audio_path"])
    if not audio_path.is_file():
        raise HTTPException(status_code=404, detail="audio file missing")
    media_types = {
        ".webm": "audio/webm",
        ".ogg": "audio/ogg",
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
    }
    return FileResponse(
        audio_path,
        media_type=media_types.get(audio_path.suffix.lower(), "application/octet-stream"),
    )
