"""SQLite 初始化与连接（schema 见 技术架构_v1.md §7）。"""
import sqlite3
from contextlib import contextmanager
from collections.abc import Iterator

from .config.settings import DB_PATH

DDL = """
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, created_at TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, user_id TEXT, topic_id TEXT, topic TEXT,
  state TEXT, created_at TEXT, audio_path TEXT, duration_s REAL,
  fragment_mode INTEGER DEFAULT 0, prep_overtime INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pipeline_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, stage TEXT,
  status TEXT, started_at TEXT, ended_at TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS artifacts(
  session_id TEXT, kind TEXT, payload TEXT, PRIMARY KEY(session_id, kind));
CREATE TABLE IF NOT EXISTS reports(
  id TEXT PRIMARY KEY, session_id TEXT, report_json TEXT,
  ref_score REAL, ref_band TEXT, score_status TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS attributions(
  report_id TEXT, pin_id TEXT, choice TEXT, created_at TEXT,
  PRIMARY KEY(report_id, pin_id));
CREATE TABLE IF NOT EXISTS focus_tracking(
  user_id TEXT, report_id TEXT, focus_id TEXT, metric_key TEXT,
  resolved INTEGER, next_report_id TEXT);
"""

@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(DDL)
        # Background pipeline threads do not survive a server restart.  Mark
        # interrupted jobs terminal so reconnected SSE clients do not wait
        # forever for events that can no longer arrive.
        conn.execute(
            "UPDATE sessions SET state='failed' "
            "WHERE state IN ('uploading','processing')"
        )
