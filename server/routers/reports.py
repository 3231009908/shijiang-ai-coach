import datetime
import json

from fastapi import APIRouter, HTTPException

from ..db import get_conn

router = APIRouter(tags=["reports"])


def _decode_report(payload: str) -> dict:
    try:
        report = json.loads(payload)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail="stored report is invalid") from exc
    if not isinstance(report, dict):
        raise HTTPException(status_code=500, detail="stored report is invalid")
    return report


@router.get("/reports/{rid}")
def get_report(rid: str):
    with get_conn() as conn:
        # A report id wins even when it happens to equal another report's
        # session id.  Session lookup is a deterministic "latest report".
        row = conn.execute(
            "SELECT id,report_json FROM reports WHERE id=? LIMIT 1", (rid,)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT id,report_json FROM reports WHERE session_id=? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (rid,),
            ).fetchone()
    if not row:
        raise HTTPException(404, "report not found")
    return _decode_report(row["report_json"])


@router.post("/reports/{rid}/attribution")
def set_attribution(rid: str, payload: dict):
    """归因确认回传：记录选择，返回该pin的variant文案（前端即时改写建议卡）。"""

    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="payload must be an object")
    pin_id = payload.get("pin_id")
    choice = payload.get("choice")
    if not isinstance(pin_id, str) or not pin_id:
        raise HTTPException(status_code=422, detail="pin_id must be a non-empty string")
    if not isinstance(choice, str) or not choice:
        raise HTTPException(status_code=422, detail="choice must be a non-empty string")

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id,report_json FROM reports WHERE id=?", (rid,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="report not found")

        report = _decode_report(row["report_json"])
        pins = report.get("sound_page", {}).get("pins", [])
        if not isinstance(pins, list):
            raise HTTPException(status_code=500, detail="stored report pins are invalid")
        pin = next(
            (
                item
                for item in pins
                if isinstance(item, dict) and item.get("id") == pin_id
            ),
            None,
        )
        if pin is None:
            raise HTTPException(status_code=404, detail="pin not found")

        attribution = pin.get("attribution")
        if not isinstance(attribution, dict):
            raise HTTPException(
                status_code=422, detail="pin does not support attribution"
            )
        options = attribution.get("options")
        variants = attribution.get("variants")
        if not isinstance(options, list) or not all(
            isinstance(option, str) for option in options
        ):
            raise HTTPException(
                status_code=500, detail="stored attribution options are invalid"
            )
        if choice not in options:
            raise HTTPException(status_code=422, detail="choice is not allowed")
        if not isinstance(variants, dict) or choice not in variants:
            raise HTTPException(
                status_code=422, detail="choice has no suggestion variant"
            )
        variant = variants[choice]
        if (
            not isinstance(variant, dict)
            or not isinstance(variant.get("how"), str)
            or not variant["how"].strip()
            or not isinstance(variant.get("drill"), str)
            or not variant["drill"].strip()
        ):
            raise HTTPException(
                status_code=422, detail="choice suggestion variant is invalid"
            )

        # Validate everything before writing so rejected requests cannot leave
        # orphaned or otherwise unusable attribution rows.
        conn.execute(
            "INSERT INTO attributions(report_id,pin_id,choice,created_at) "
            "VALUES(?,?,?,?) "
            "ON CONFLICT(report_id,pin_id) DO UPDATE SET "
            "choice=excluded.choice, created_at=excluded.created_at",
            (row["id"], pin_id, choice, datetime.datetime.now().isoformat()),
        )
    return {"pin_id": pin_id, "choice": choice, "variant": variant}
