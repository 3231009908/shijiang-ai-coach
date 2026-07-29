import json
from fastapi import APIRouter
from ..db import get_conn

router = APIRouter(tags=["history"])

@router.get("/history")
def get_history(user_id: str = "local"):
    """练习列表 + 五维趋势 + 焦点闭环数据（骨架：直接聚合reports表）。"""
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT r.id, r.session_id, r.ref_band, r.score_status, r.created_at,
                      s.topic, s.duration_s, r.report_json
               FROM reports r JOIN sessions s ON s.id=r.session_id
               WHERE s.user_id=? ORDER BY r.created_at DESC""", (user_id,)).fetchall()
    items, radar_series = [], []
    for row in rows:
        rep = json.loads(row["report_json"])
        items.append({
            "report_id": row["id"], "topic": row["topic"],
            "created_at": row["created_at"], "ref_band": row["ref_band"],
            "score_status": row["score_status"],
            "focus_text": (rep.get("focus") or {}).get("phenomenon", {}).get("text", ""),
        })
        if rep.get("radar"):
            radar_series.append({"created_at": row["created_at"], **rep["radar"]})
    # TODO: focus_tracking 闭环判定（对比 metric_key 前后值）
    return {"items": items, "radar_series": radar_series, "focus_loop": []}
