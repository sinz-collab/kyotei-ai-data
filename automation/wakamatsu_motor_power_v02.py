"""Display-only Wakamatsu motor-power model v0.2.

This module is intentionally isolated from prediction inputs.  Its output may be
attached to public JSON, but must never be fed back into probabilities, tickets,
ST, attack, defence, or wall calculations.
"""
from __future__ import annotations

import math
import os
from typing import Any


MODEL_VERSION = "wakamatsu_motor_power_v0.2"
MODEL_ENV = "WAKAMATSU_MOTOR_POWER_MODEL"
RANK_THRESHOLDS = (
    (90.0, "S+"), (80.0, "S"), (70.0, "S-"),
    (65.0, "A+"), (59.0, "A"), (55.0, "A-"),
    (45.0, "B+"), (40.0, "B"), (35.0, "B-"),
    (29.0, "C+"), (24.0, "C"), (0.0, "C-"),
)


def selected_model() -> str:
    """Return v0.2 by default; ``legacy`` provides an immediate rollback."""
    value = os.environ.get(MODEL_ENV, "v0.2").strip().lower()
    return "legacy" if value in {"legacy", "v0.1", "old"} else "v0.2"


def _number(value: Any, low: float | None = None, high: float | None = None) -> float | None:
    if value in (None, "", "-", "―") or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    if low is not None and parsed < low:
        return None
    if high is not None and parsed > high:
        return None
    return parsed


def _mean(values: list[float | None]) -> float | None:
    usable = [value for value in values if value is not None]
    return sum(usable) / len(usable) if usable else None


def _clip(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _rank(score: float) -> str:
    # The caller deliberately passes the unrounded score.
    return next(label for threshold, label in RANK_THRESHOLDS if score >= threshold)


def calculate_motor_power_v02(
    boats: list[dict[str, Any]],
    meeting_audit: list[dict[str, Any]] | None,
    *,
    live: bool,
) -> dict[int, dict[str, Any]]:
    """Calculate independent per-boat display scores for one six-boat race."""
    audits = {
        int(lane): row
        for row in (meeting_audit or [])
        if isinstance(row, dict)
        and (lane := _number(row.get("lane"), 1, 6)) is not None
    }
    normalized: dict[int, dict[str, Any]] = {}
    for row in boats:
        lane_value = _number(row.get("lane"), 1, 6)
        if lane_value is None:
            continue
        lane = int(lane_value)
        normalized[lane] = {
            "motor2": _number(row.get("motor2"), 0, 100),
            "motor3": _number(row.get("motor3"), 0, 100),
            "recent2": _number(row.get("recent2"), 0, 100),
            "recent3": _number(row.get("recent3"), 0, 100),
            "turn": _number(row.get("turn"), 0.001),
            "lap": _number(row.get("lap"), 0.001),
        }

    turn_values = [row["turn"] for row in normalized.values() if row["turn"] is not None]
    lap_values = [row["lap"] for row in normalized.values() if row["lap"] is not None]
    turn_average = sum(turn_values) / len(turn_values) if live and len(turn_values) >= 3 else None
    lap_average = sum(lap_values) / len(lap_values) if live and len(lap_values) >= 3 else None

    results: dict[int, dict[str, Any]] = {}
    for lane, row in normalized.items():
        cumulative_average = _mean([row["motor2"], row["motor3"]])
        recent_average = _mean([row["recent2"], row["recent3"]])
        motor_component = 0.0 if cumulative_average is None else cumulative_average - 50.0
        recent_component = 0.0 if recent_average is None else recent_average - 50.0

        audit = audits.get(lane)
        audit_available = isinstance(audit, dict) and audit.get("available") is not False
        level = _number(audit.get("level_score"), -1, 1) if audit_available else None
        trend = _number(audit.get("trend_score"), -1, 1) if audit_available else None
        run_count_value = _number(audit.get("run_count"), 0) if audit_available else None
        run_count = int(run_count_value) if run_count_value is not None else 0

        base_score = 50.0 + 0.15 * motor_component + 0.10 * recent_component + 30.0 * (level or 0.0)

        turn_delta = turn_average - row["turn"] if turn_average is not None and row["turn"] is not None else None
        lap_delta = lap_average - row["lap"] if lap_average is not None and row["lap"] is not None else None
        live_adjustment = 0.0
        if turn_delta is not None:
            live_adjustment += 40.0 * turn_delta
        if lap_delta is not None:
            live_adjustment += 15.0 * lap_delta
        if turn_delta is not None and lap_delta is not None and turn_delta * lap_delta > 0:
            live_adjustment *= 1.15
        live_adjustment = _clip(live_adjustment, -12.0, 22.0) if live else 0.0

        quality = _clip((run_count - 1) / 3.0, 0.0, 1.0)
        direction_factor = 1.0 if not live else (1.0 if trend is not None and trend * live_adjustment > 0 else 0.5)
        trend_adjustment = 0.0 if trend is None else 4.0 * trend * quality * direction_factor
        raw_score = _clip(base_score + live_adjustment + trend_adjustment, 0.0, 100.0)

        material_available = any(
            value is not None
            for value in (
                cumulative_average,
                recent_average,
                level,
                trend,
                turn_delta if live else None,
                lap_delta if live else None,
            )
        )
        missing = []
        if cumulative_average is None:
            missing.append("cumulative_motor_rates")
        if recent_average is None:
            missing.append("recent_10_motor_rates")
        if not audit_available or (level is None and trend is None):
            missing.append("meeting_form_audit")
        if live and turn_delta is None:
            missing.append("turn_time")
        if live and lap_delta is None:
            missing.append("lap_time")

        results[lane] = {
            "grade": _rank(raw_score) if material_available else None,
            "score": round(raw_score, 1) if material_available else None,
            "available": material_available,
            "source": MODEL_VERSION if material_available else "insufficient",
            "stage": "live" if live else "morning",
            "modelVersion": MODEL_VERSION,
            "baseScore": round(base_score, 6) if material_available else None,
            "liveAdjustment": round(live_adjustment, 6) if material_available else None,
            "meetingTrendAdjustment": round(trend_adjustment, 6) if material_available else None,
            "finalScore": round(raw_score, 6) if material_available else None,
            "missing": {
                "components": missing,
                "turnValidCount": len(turn_values) if live else 0,
                "lapValidCount": len(lap_values) if live else 0,
            },
            "components": {
                "motorCumulative": None if cumulative_average is None else round(motor_component, 6),
                "motorRecent10": None if recent_average is None else round(recent_component, 6),
                "meetingLevel": level,
                "meetingTrend": trend,
                "runCount": run_count if audit_available else None,
                "quality": round(quality, 6) if audit_available else None,
                "directionFactor": direction_factor if trend is not None else None,
                "turnDelta": None if turn_delta is None else round(turn_delta, 6),
                "lapDelta": None if lap_delta is None else round(lap_delta, 6),
            },
        }
    return results
