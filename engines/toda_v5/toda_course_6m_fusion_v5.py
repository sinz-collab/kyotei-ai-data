from __future__ import annotations

import math
from datetime import date, datetime

from toda_utils_v5 import LANES, normalize_map


FUSION_WEIGHT = 0.30
PRIOR_STRENGTH = 8.0


def _finite_number(value):
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if len(text) == 8 and text.isdigit():
            return datetime.strptime(text, "%Y%m%d").date()
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _course_row(racer, course, prediction_date):
    rows = racer.get("recent_course_6m_by_course")
    if not isinstance(rows, dict):
        return None, "missing"
    row = rows.get(str(course), rows.get(course))
    if not isinstance(row, dict):
        return None, "missing_course"
    if row.get("status") != "available":
        return None, "unavailable"
    period_months = _finite_number(row.get("period_months"))
    if period_months != 6:
        return None, "invalid_period"
    row_course = _finite_number(row.get("course"))
    if row_course is not None and int(row_course) != int(course):
        return None, "course_mismatch"
    starts = _finite_number(row.get("starts"))
    win_rate = _finite_number(row.get("win_rate"))
    if starts is None or starts < 0 or win_rate is None or not 0 <= win_rate <= 1:
        return None, "invalid_value"
    as_of = _parse_date(row.get("as_of"))
    if prediction_date is None or as_of is None:
        return None, "invalid_as_of"
    if as_of > prediction_date:
        return None, "future_data"
    return {"starts": starts, "win_rate": win_rate, "as_of": as_of.isoformat()}, None


def apply_course_6m_win_fusion(current_win, racers, prediction_date, course_map=None, stage="morning"):
    """Apply the specified 70% P + 30% normalized-Q fusion exactly once.

    ``current_win`` is the engine's post-development percentage map. Invalid or
    future six-month rows use that boat's P as Q input, as required.
    """
    raw_p = {}
    for lane in LANES:
        value = _finite_number((current_win or {}).get(str(lane)))
        if value is None or value < 0:
            raise ValueError(f"invalid_current_win_lane_{lane}")
        raw_p[str(lane)] = value
    total_p = sum(raw_p.values())
    if total_p <= 0:
        raise ValueError("current_win_total_must_be_positive")
    p = {key: value / total_p for key, value in raw_p.items()}

    by_lane = {int(racer.get("lane")): racer for racer in racers or [] if racer.get("lane") is not None}
    target_date = _parse_date(prediction_date)
    q_raw = {}
    rows = {}
    for lane in LANES:
        key = str(lane)
        racer = by_lane.get(lane) or {}
        selected_course = int(
            (course_map or {}).get(lane, (course_map or {}).get(key, 0))
            or racer.get("actual_course")
            or racer.get("entry_course")
            or lane
        )
        recent, fallback_reason = _course_row(racer, selected_course, target_date)
        if recent is None:
            q_raw[key] = p[key]
            rows[key] = {
                "course": selected_course,
                "p": p[key],
                "qInput": p[key],
                "fallbackToP": True,
                "fallbackReason": fallback_reason,
            }
            continue
        confidence = recent["starts"] / (recent["starts"] + PRIOR_STRENGTH)
        q_value = confidence * recent["win_rate"] + (1.0 - confidence) * p[key]
        q_raw[key] = q_value
        rows[key] = {
            "course": selected_course,
            "p": p[key],
            "r": recent["win_rate"],
            "n": recent["starts"],
            "c": confidence,
            "qInput": q_value,
            "asOf": recent["as_of"],
            "fallbackToP": False,
            "fallbackReason": None,
        }

    q_total = sum(q_raw.values())
    q = ({key: value / q_total for key, value in q_raw.items()} if q_total > 0 else dict(p))
    fused_fraction = {
        key: (1.0 - FUSION_WEIGHT) * p[key] + FUSION_WEIGHT * q[key]
        for key in p
    }
    fused = normalize_map({key: value * 100.0 for key, value in fused_fraction.items()}, floor=0.0)
    for key in rows:
        rows[key]["qNormalized"] = q[key]
        rows[key]["fused"] = fused_fraction[key]

    audit = {
        "method": "course_6m_win_rate_70p_30q",
        "stage": stage,
        "applied": True,
        "appliedOnce": True,
        "fusionWeight": FUSION_WEIGHT,
        "priorStrength": PRIOR_STRENGTH,
        "predictionDate": target_date.isoformat() if target_date else None,
        "rows": rows,
        "qRawTotal": q_total,
        "probabilitySum": round(sum(fused.values()), 10),
    }
    return fused, audit
