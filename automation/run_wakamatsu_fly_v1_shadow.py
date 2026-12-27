"""Shadow-only adapter for the frozen Wakamatsu fly v1.0 RC1 model.

The source venue JSON is read-only.  Results are written to a separate shadow
tree and the legacy probability remains the selected value in every case.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
import sys
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = REPO_ROOT / "engines" / "wakamatsu_fly_v1_0"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from engines.wakamatsu_fly_v1_0 import engine as rc_engine  # noqa: E402
from automation.apply_wakamatsu_v2 import atomic_write_json  # noqa: E402
from automation.wakamatsu_fly_tickets_v1 import fly_level, normalize_event_type  # noqa: E402
from automation.wakamatsu_motor_power_v02 import (  # noqa: E402
    calculate_motor_power_v02,
    selected_model as selected_motor_power_model,
)


MODEL_NAME = rc_engine.VERSION
SHADOW_SCHEMA = "wakamatsu_fly_v1_shadow_v1"
LEGACY_COURSE_SNAPSHOT_AS_OF = "2026-10-20"
WAKAMATSU_COURSE_AVG_ST = {
    1: 0.153966,
    2: 0.160921,
    3: 0.154791,
    4: 0.156314,
    5: 0.161681,
    6: 0.170850,
}
MOTOR_GRADES = (
    (85.0, "S+"), (78.0, "S"), (71.0, "S-"),
    (64.0, "A+"), (58.0, "A"), (52.0, "A-"),
    (46.0, "B+"), (40.0, "B"), (34.0, "B-"),
    (28.0, "C+"), (21.0, "C"), (0.0, "C-"),
)


class AdapterFallback(ValueError):
    """A saved input is not safe for the RC; retain the legacy value."""


def load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"json_object_required: {path}")
    return value


def _number(value: Any) -> float | None:
    if value in (None, "", "-", "―") or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _first(source: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if source.get(key) not in (None, "", [], {}):
            return source[key]
    return None


def _entries(race: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    live = race.get("live") if isinstance(race.get("live"), dict) else {}
    names = ("exhibition",) if kind == "exhibition" else ("original", "original_exhibition")
    for owner in (live, race):
        for name in names:
            value = owner.get(name)
            if isinstance(value, dict) and isinstance(value.get("entries"), list):
                return value["entries"]
    return []


def _indexed(entries: list[dict[str, Any]], label: str) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise AdapterFallback(f"{label}_entry_invalid")
        lane = _number(_first(entry, "lane", "boat", "boat_no"))
        if lane is None:
            raise AdapterFallback(f"{label}_lane_missing")
        result[int(lane)] = entry
    if sorted(result) != list(range(1, 7)):
        raise AdapterFallback(f"{label}_six_lanes_required")
    return result


def _exhibition_order(entries: list[dict[str, Any]]) -> list[int]:
    by_course: list[tuple[int, int]] = []
    for entry in entries:
        lane = _number(entry.get("lane"))
        course = _number(_first(entry, "exhibition_course", "course"))
        if lane is None or course is None:
            raise AdapterFallback("exhibition_entry_order_unknown")
        if int(lane) != lane or int(course) != course:
            raise AdapterFallback("exhibition_entry_order_invalid")
        by_course.append((int(course), int(lane)))
    if sorted(course for course, _ in by_course) != list(range(1, 7)):
        raise AdapterFallback("exhibition_entry_order_invalid")
    return [lane for _, lane in sorted(by_course)]


def _tide_input(payload: dict[str, Any], race: dict[str, Any]) -> dict[str, Any]:
    target_date = str(payload.get("date") or "")[:10]
    deadline = str(race.get("deadline") or "")
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", deadline)
    if not match:
        raise AdapterFallback("deadline_invalid")
    race_minute = int(match.group(1)) * 60 + int(match.group(2))
    tide = race.get("tide") if isinstance(race.get("tide"), dict) else payload.get("tide")
    if not isinstance(tide, dict) or str(tide.get("date") or target_date)[:10] != target_date:
        raise AdapterFallback("tide_source_unknown")
    events = []
    for event in tide.get("events") or []:
        if not isinstance(event, dict):
            continue
        event_match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(event.get("time") or ""))
        level = _number(event.get("level"))
        kind_text = str(event.get("type") or "")
        kind = "満潮" if kind_text in {"満潮", "high"} else "干潮" if kind_text in {"干潮", "low"} else None
        if event_match and level is not None and kind:
            minute = int(event_match.group(1)) * 60 + int(event_match.group(2))
            events.append((minute, kind, str(event.get("time")), level))
    # Keep today's event list unchanged; only the RC1 adapter reads tomorrow.
    next_day = tide.get("nextDay")
    if isinstance(next_day, dict) and next_day.get("date") == (date.fromisoformat(target_date) + timedelta(days=1)).isoformat():
        for event in next_day.get("events") or []:
            if not isinstance(event, dict):
                continue
            event_match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(event.get("time") or ""))
            level = _number(event.get("level"))
            kind = event.get("type")
            if event_match and level is not None and kind in {"満潮", "干潮"}:
                hour, minute = map(int, event_match.groups())
                if 0 <= hour < 24 and 0 <= minute < 60:
                    events.append((1440 + hour * 60 + minute, kind, str(event.get("time")), level))
    events.sort()
    previous = next((event for event in reversed(events) if event[0] <= race_minute), None)
    following = next((event for event in events if event[0] > race_minute), None)
    if previous is None or following is None or previous[1] == following[1]:
        raise AdapterFallback("tide_bracket_unavailable")
    phase = "下げ潮" if previous[1] == "満潮" else "上げ潮"
    return {
        "開催日": target_date,
        "締切時刻": deadline,
        "上げ下げ": phase,
        "直前潮汐": previous[1],
        "直後潮汐": following[1],
        "直前潮汐時刻": previous[2],
        "直後潮汐時刻": following[2],
        "直前潮位cm": previous[3],
        "直後潮位cm": following[3],
    }


def _course_snapshot(
    payload: dict[str, Any], race: dict[str, Any], racer: dict[str, Any], lane: int,
    course: int, entry_changed: bool,
) -> Any:
    inline = _first(
        racer,
        "wakamatsu_fly_course_stats",
        "wakamatsuFlyCourseStats",
        "コース別成績JSON",
    )
    if inline is not None:
        return inline
    snapshots = payload.get("wakamatsuFlyCourseStats")
    if isinstance(snapshots, dict):
        player_id = _first(racer, "player_id", "registration_no", "reg_no")
        value = snapshots.get(str(player_id)) if player_id is not None else None
        if value is None:
            value = snapshots.get(str(lane))
        if value is not None:
            return value

    # On a changed entry, follow the racer to the actual course using the
    # saved pre-deadline six-month snapshot.  The legacy diagnostics path
    # below remains untouched for 123456 to preserve normal-entry parity.
    if entry_changed:
        recent = racer.get("recent_course_6m_by_course")
        if isinstance(recent, dict):
            row = recent.get(str(course), recent.get(course))
            if isinstance(row, dict):
                starts = int(_number(row.get("starts")) or 0)
                win_rate = _number(row.get("win_rate"))
                top3_rate = _number(row.get("top3_rate"))
                as_of = str(row.get("as_of") or "")[:10]
                kimarite = row.get("kimarite") if isinstance(row.get("kimarite"), dict) else {}
                if as_of and win_rate is not None and top3_rate is not None:
                    aptitude = _number(row.get("aptitude_score"))
                    available = starts >= 10 and aptitude is not None
                    return {
                        str(course): {
                            "as_of": as_of,
                            "win_rate": win_rate,
                            "top3_rate": top3_rate,
                            "starts": starts,
                            "aptitude_score": aptitude,
                            "status": "available" if available else "unavailable",
                            "kimarite": {
                                key: _number(kimarite.get(key)) or 0.0
                                for key in ("差し", "まくり", "まくり差し")
                            },
                        }
                    }
        # No starts in the actual course is a valid saved-data state, not an
        # unknown entry.  Let the frozen model apply its existing median
        # imputation instead of falling back solely because the entry changed.
        return {
            str(course): {
                "as_of": LEGACY_COURSE_SNAPSHOT_AS_OF,
                "win_rate": None,
                "top3_rate": None,
                "starts": 0,
                "aptitude_score": None,
                "status": "unavailable",
                "kimarite": {"差し": 0.0, "まくり": 0.0, "まくり差し": 0.0},
            }
        }

    # The existing Wakamatsu engine records its pre-deadline player-course DB
    # lookup in final diagnostics.  Reuse that saved input; do not query a live
    # or post-race source.  The frozen DB artifact was built through 2026-10-20.
    final = race.get("predictionFinal")
    base_audit = (
        (((final or {}).get("diagnostics") or {}).get("fullReflection") or {})
        .get("baseAudit", {})
        if isinstance(final, dict)
        else {}
    )
    lane_audit = base_audit.get(str(lane), base_audit.get(lane))
    if not isinstance(lane_audit, dict):
        raise AdapterFallback("course_snapshot_provenance_unknown")
    position_rows = []
    for position in ("win", "second", "third"):
        row = (lane_audit.get(position) or {}).get("player_course")
        position_rows.append(row if isinstance(row, dict) else {})
    available_rows = [row for row in position_rows if row.get("available") is True]
    starts = max((int(_number(row.get("starts")) or 0) for row in available_rows), default=0)
    observed = [_number(row.get("observed")) for row in position_rows]
    win_rate = observed[0]
    top3_rate = None if any(value is None for value in observed) else min(1.0, sum(observed))
    kimarite_starts = int(_number(racer.get("boaters_kimarite_starts")) or 0)

    def count_from_rate(key: str) -> float:
        rate = _number(racer.get(key))
        return 0.0 if rate is None else rate * kimarite_starts / 100.0

    record = {
        "as_of": LEGACY_COURSE_SNAPSHOT_AS_OF,
        "win_rate": win_rate,
        "top3_rate": top3_rate,
        "starts": starts,
        "aptitude_score": 1.0 if starts >= 10 else None,
        "status": "available" if starts >= 10 and win_rate is not None and top3_rate is not None else "unavailable",
        "kimarite": {
            "差し": count_from_rate("boaters_sashi_rate"),
            "まくり": count_from_rate("boaters_makuri_rate"),
            "まくり差し": count_from_rate("boaters_makuri_sashi_rate"),
        },
    }
    return {str(lane): record}


def _group_day(value: Any) -> int | None:
    text = str(value or "")
    if "初日" in text:
        return 1
    match = re.search(r"(\d+)日目", text)
    return int(match.group(1)) if match else None


def _prior_st(racer: dict[str, Any], event_day: int) -> list[float]:
    if event_day <= 1:
        return []
    groups = racer.get("season_groups")
    if not isinstance(groups, list):
        raise AdapterFallback("prior_st_provenance_unknown")
    result = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_day = _group_day(group.get("day"))
        if group_day is None or group_day >= event_day:
            continue
        runs = group.get("runs")
        if not isinstance(runs, list):
            raise AdapterFallback("prior_st_runs_unknown")
        for run in runs:
            if not isinstance(run, dict):
                continue
            st = _number(run.get("st"))
            if st is not None and st >= 0:
                result.append(st)
    return result


def build_model_input(
    payload: dict[str, Any], race: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[int, list[float]], list[int]]:
    if payload.get("venueId") not in (None, "wakamatsu") or payload.get("venue") not in (None, "若松", "wakamatsu"):
        raise AdapterFallback("wakamatsu_payload_required")
    final = race.get("predictionFinal")
    if not isinstance(final, dict) or final.get("phase") != "final":
        raise AdapterFallback("direct_prediction_required")
    racers = race.get("racers")
    if not isinstance(racers, list) or len(racers) != 6:
        raise AdapterFallback("six_racers_required")
    racers_by_lane = {int(_number(racer.get("lane")) or 0): racer for racer in racers if isinstance(racer, dict)}
    if sorted(racers_by_lane) != list(range(1, 7)):
        raise AdapterFallback("six_unique_racers_required")
    exhibition_entries = _entries(race, "exhibition")
    exhibition = _indexed(exhibition_entries, "exhibition")
    original = _indexed(_entries(race, "original"), "original_exhibition")
    order = _exhibition_order(exhibition_entries)
    course_by_lane = {lane: course for course, lane in enumerate(order, 1)}
    entry_changed = order != list(range(1, 7))
    direct = race.get("direct") if isinstance(race.get("direct"), dict) else (race.get("live") or {}).get("direct")
    if not isinstance(direct, dict):
        raise AdapterFallback("direct_input_missing")
    wind_code = _number(_first(direct, "wind_direction", "windDirection", "wind_direction_code"))
    wind_speed = _number(_first(direct, "wind_speed", "windSpeed"))
    if wind_code is None or wind_speed is None or int(wind_code) not in range(1, 17):
        raise AdapterFallback("wind_direction_code_unknown")
    event_day = int(_number(_first(race, "eventDay", "event_day")) or _number((race.get("race_meta") or {}).get("day_no")) or 1)
    race_input = _tide_input(payload, race)
    race_input.update({"風速m_s": wind_speed, "風向コード": int(wind_code)})
    boats = []
    prior_st: dict[int, list[float]] = {}
    for lane in range(1, 7):
        racer = racers_by_lane[lane]
        ex = exhibition[lane]
        original_entry = original[lane]
        course = course_by_lane[lane]
        boats.append({
            "艇番": lane,
            "実コース": course,
            "全国勝率": racer.get("nat_win"),
            "平均ST": racer.get("avg_st"),
            "展示タイム": _first(ex, "exhibition_time", "display_time", "time"),
            "オリジナル直線": original_entry.get("straight_time"),
            "オリジナル回り足": original_entry.get("turn_time"),
            "オリジナル一周": original_entry.get("lap_time"),
            "展示ST": _first(ex, "start_raw", "start_time", "exhibition_st", "st"),
            "コース別成績JSON": _course_snapshot(
                payload, race, racer, lane, course, entry_changed
            ),
            "直近6か月コース別": racer.get("recent_course_6m_by_course"),
            "モーター2連率": racer.get("motor_2"),
            "モーター3連率": racer.get("motor_3"),
            "モーター直近": racer.get("motor_recent"),
            "節間走": racer.get("season_groups"),
        })
        prior_st[lane] = _prior_st(racer, event_day)
    return race_input, boats, prior_st, order


def _legacy_probability(race: dict[str, Any]) -> float | None:
    final = race.get("predictionFinal")
    value = _number((final or {}).get("lane1FlyProbability")) if isinstance(final, dict) else None
    if value is not None and 0 <= value <= 100:
        return value
    lane1_win = _number(((final or {}).get("win") or {}).get("1")) if isinstance(final, dict) else None
    return 100.0 - lane1_win if lane1_win is not None and 0 <= lane1_win <= 100 else None


def _finite_mean(values: list[float | None]) -> float | None:
    usable = [float(value) for value in values if value is not None and math.isfinite(float(value))]
    return sum(usable) / len(usable) if usable else None


def _clip(value: float | None, low: float = -2.0, high: float = 2.0) -> float | None:
    return None if value is None else max(low, min(high, float(value)))


def _public_rc1_score(value: float | None) -> float | None:
    """Map the RC1 standardized -2..2 component range onto the public 0..100 scale."""
    clipped = _clip(value)
    return None if clipped is None else round((clipped + 2.0) * 25.0, 2)


def _valid_st(value: Any) -> float | None:
    parsed = _number(value)
    return parsed if parsed is not None and 0.01 <= parsed <= 0.40 else None


def _course_st(boat: dict[str, Any], course: int) -> float | None:
    snapshot = boat.get("直近6か月コース別") or boat.get("コース別成績JSON")
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except (TypeError, ValueError):
            return None
    if not isinstance(snapshot, dict):
        return None
    row = snapshot.get(str(course), snapshot.get(course))
    return _valid_st(_first(row, "avg_st", "average_st")) if isinstance(row, dict) else None


def _effective_st(
    boat: dict[str, Any], prior: list[float], course: int
) -> tuple[float | None, str | None, bool, dict[str, Any]]:
    """Resolve ST without ever treating missing/invalid data as a real zero."""
    normal = _valid_st(boat.get("平均ST"))
    valid_prior = [value for value in (_valid_st(item) for item in prior) if value is not None]
    meeting = sum(valid_prior) / len(valid_prior) if valid_prior else None
    course_six_month = _course_st(boat, course)
    exhibition = _valid_st(boat.get("展示ST"))
    venue_course = WAKAMATSU_COURSE_AVG_ST.get(course)
    # Preserve the pre-fix calculation exactly whenever normal ST exists.
    current_st = (
        0.75 * normal + 0.25 * meeting
        if normal is not None and meeting is not None else normal
    )
    candidates = {
        "normal_avg_st": current_st,
        "meeting_avg_st": meeting,
        "course_6m_avg_st": course_six_month,
        # A single exhibition ST is deliberately shrunk 65% toward the
        # historical Wakamatsu course mean; it is never copied directly.
        "exhibition_st_estimate": (
            0.65 * venue_course + 0.35 * exhibition
            if exhibition is not None and venue_course is not None else None
        ),
        "wakamatsu_course_avg_st": venue_course,
    }
    source = next((key for key, value in candidates.items() if value is not None), None)
    value = candidates.get(source) if source else None
    return value, source, source not in (None, "normal_avg_st"), {
        "normalAvgSt": normal,
        "currentFormulaSt": current_st,
        "meetingAvgSt": meeting,
        "meetingSamples": len(valid_prior),
        "course6mAvgSt": course_six_month,
        "exhibitionSt": exhibition,
        "wakamatsuCourseAvgSt": venue_course,
    }


def _motor_power(boat: dict[str, Any]) -> dict[str, Any]:
    """Display-only absolute motor evaluation based on the existing motor score."""
    recent = boat.get("モーター直近")
    recent = recent if isinstance(recent, dict) and recent.get("available") is True else {}
    m2, m3 = _number(boat.get("モーター2連率")), _number(boat.get("モーター3連率"))
    r2, r3 = _number(recent.get("top2_rate")), _number(recent.get("top3_rate"))
    exhibition_rank = _number(recent.get("avg_exhibition_rank"))
    available = any(value is not None for value in (m2, m3, r2, r3, exhibition_rank))
    if not available:
        return {"grade": None, "score": None, "available": False, "source": "insufficient"}

    # Reuse the production Fukuoka motor-grade components, then add the
    # Wakamatsu engine's absolute cumulative-rate component and live foot.
    recent_score = 0.0
    if r2 is not None:
        recent_score += max(-1.2, min(1.2, (r2 - 33.0) / 30.0)) * 1.50
    if r3 is not None:
        recent_score += max(-1.2, min(1.2, (r3 - 50.0) / 35.0)) * 1.20
    if exhibition_rank is not None:
        recent_score += max(-1.0, min(1.0, (4.0 - exhibition_rank) / 2.5)) * 0.80
    finishes = [int(value) for value in recent.get("finishes") or [] if str(value).isdigit() and 1 <= int(value) <= 6]
    if finishes:
        recent_average = sum(finishes[-5:]) / len(finishes[-5:])
        recent_score += max(-1.0, min(1.0, (3.5 - recent_average) / 2.5)) * 0.80
    cumulative = None
    if m2 is not None or m3 is not None:
        cumulative = max(-1.0, min(1.0, (((m2 or 35.0) - 35.0) / 12.0) * 0.58 + (((m3 or 52.0) - 52.0) / 16.0) * 0.42))
    live_parts = []
    for key, baseline, scale in (("展示タイム", 6.85, 0.12), ("オリジナル直線", 6.00, 0.15), ("オリジナル回り足", 5.60, 0.15), ("オリジナル一周", 36.80, 0.45)):
        value = _number(boat.get(key))
        if value is not None:
            live_parts.append(max(-1.0, min(1.0, (baseline - value) / scale)))
    live = sum(live_parts) / len(live_parts) if live_parts else None
    score = 50.0 + 7.0 * recent_score
    if cumulative is not None:
        score += 14.0 * cumulative
    if live is not None:
        score += 8.0 * live
    score = round(max(0.0, min(100.0, score)), 1)
    grade = next(label for threshold, label in MOTOR_GRADES if score >= threshold)
    return {
        "grade": grade, "score": score, "available": True,
        "source": "existing_motor_grade_extended_absolute_v1",
        "stage": "live" if live is not None else "morning",
        "components": {
            "cumulative": None if cumulative is None else round(cumulative, 4),
            "recent10": round(recent_score, 4),
            "liveFoot": None if live is None else round(live, 4),
        },
    }


def _rc1_pair_score(inside: dict[str, Any], outside: dict[str, Any]) -> dict[str, float | None]:
    """Use the frozen RC1 threat decomposition for one outside-vs-inside duel."""
    inside_st = inside.get("predictedSt")
    outside_st = outside.get("predictedSt")
    start = _clip((inside_st - outside_st) / 0.04) if inside_st is not None and outside_st is not None else None

    def lower_is_better(key: str, scale: float) -> float | None:
        left, right = _number(inside.get(key)), _number(outside.get(key))
        return _clip((left - right) / scale) if left is not None and right is not None else None

    exhibition = lower_is_better("展示タイム", 0.1)
    straight = lower_is_better("オリジナル直線", 0.1)
    turn = lower_is_better("オリジナル回り足", 0.1)
    lap = lower_is_better("オリジナル一周", 0.3)
    inside_ability, outside_ability = _number(inside.get("全国勝率")), _number(outside.get("全国勝率"))
    ability = _clip((outside_ability - inside_ability) / 1.5) if inside_ability is not None and outside_ability is not None else None
    breakthrough = _finite_mean([exhibition, straight])
    sustain = _finite_mean([ability, turn, lap])
    threat = _finite_mean([start, breakthrough, sustain])
    return {
        "start": start,
        "breakthrough": breakthrough,
        "sustain": sustain,
        "threat": threat,
    }


def build_rc1_attack_map(
    boats: list[dict[str, Any]],
    prior_st: dict[int, list[float]],
    order: list[int],
    rc_result: dict[str, Any],
    meeting_form_audit: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Expose display-only RC1 internals without changing any prediction output."""
    by_lane: dict[int, dict[str, Any]] = {}
    power_rows = []
    for source in boats:
        recent = source.get("モーター直近")
        recent = recent if isinstance(recent, dict) and recent.get("available") is True else {}
        power_rows.append({
            "lane": source.get("艇番"),
            "motor2": source.get("モーター2連率"),
            "motor3": source.get("モーター3連率"),
            "recent2": recent.get("top2_rate"),
            "recent3": recent.get("top3_rate"),
            "turn": source.get("オリジナル回り足"),
            "lap": source.get("オリジナル一周"),
        })
    v02_motor_power = calculate_motor_power_v02(
        power_rows,
        meeting_form_audit,
        live=True,
    ) if selected_motor_power_model() == "v0.2" else {}
    course_by_lane = {lane: course for course, lane in enumerate(order, 1)}
    for source in boats:
        lane = int(source["艇番"])
        st, st_source, st_imputed, st_inputs = _effective_st(
            source, prior_st.get(lane, []), course_by_lane[lane]
        )
        by_lane[lane] = {
            **source, "predictedSt": st, "predictedStSource": st_source,
            "predictedStImputed": st_imputed, "predictedStInputs": st_inputs,
            "motorPower": (
                v02_motor_power.get(lane)
                if selected_motor_power_model() == "v0.2"
                else _motor_power(source)
            ),
        }

    comparisons = []
    for inside_course in range(1, 7):
        for outside_course in range(inside_course + 1, 7):
            inside_lane, outside_lane = order[inside_course - 1], order[outside_course - 1]
            components = _rc1_pair_score(by_lane[inside_lane], by_lane[outside_lane])
            comparisons.append({
                "insideLane": inside_lane,
                "insideCourse": inside_course,
                "outsideLane": outside_lane,
                "outsideCourse": outside_course,
                "attackWallEdgeRaw": None if components["threat"] is None else round(float(components["threat"]), 4),
                "outsideAdvantage": _public_rc1_score(components["threat"]),
            })

    lane1 = by_lane[1]
    rows = []
    for course, lane in enumerate(order, 1):
        duel = _rc1_pair_score(lane1, by_lane[lane]) if lane != 1 else None
        attack_raw = duel["threat"] if duel else None
        wall_raw = duel["sustain"] if duel else None
        rows.append({
            "lane": lane,
            "entryCourse": course,
            "predictedSt": None if by_lane[lane]["predictedSt"] is None else round(float(by_lane[lane]["predictedSt"]), 4),
            "predictedStSource": by_lane[lane]["predictedStSource"],
            "predictedStImputed": by_lane[lane]["predictedStImputed"],
            "predictedStInputs": by_lane[lane]["predictedStInputs"],
            "motorPower": by_lane[lane]["motorPower"],
            "attack": _public_rc1_score(attack_raw),
            "wall": _public_rc1_score(wall_raw),
            "attackRaw": None if attack_raw is None else round(float(attack_raw), 4),
            "wallRaw": None if wall_raw is None else round(float(wall_raw), 4),
        })

    candidates = [row for row in rows if row["lane"] != 1 and row["attack"] is not None]
    primary = max(candidates, key=lambda row: (float(row["attack"]), -int(row["entryCourse"]))) if candidates else None
    primary_lane = int(primary["lane"]) if primary else None
    linked_lane = None
    if primary is not None and int(primary["entryCourse"]) < 6:
        linked_lane = order[int(primary["entryCourse"])]

    head = round(float(rc_result["head_fly_probability"]) * 100.0, 6)
    complete = round(float(rc_result["complete_fly_probability"]) * 100.0, 6)
    return {
        "status": "complete",
        "scope": "wakamatsu_rc1_internal",
        "modelVersion": MODEL_NAME,
        "headFlyProbability": head,
        "completeFlyProbability": complete,
        "primaryAttacker": primary_lane,
        "linkedAttacker": linked_lane,
        "lane1Defense": round(100.0 - head, 6),
        "lane1Survival": round(100.0 - complete, 6),
        "entryOrder": order,
        "pairComparisonCount": len(comparisons),
        "pairComparisons": comparisons,
        "boats": rows,
        "scoreSpec": {
            "source": "wakamatsu_fly_v1.0_rc1_threat_components",
            "rawRange": [-2.0, 2.0],
            "publicRange": [0.0, 100.0],
            "mapping": "clip(raw,-2,2)*25+50",
            "levelThresholds": [80.0, 60.0, 40.0, 20.0],
        },
    }


def evaluate_race(payload: dict[str, Any], race: dict[str, Any]) -> dict[str, Any]:
    legacy = _legacy_probability(race)
    base = {
        "race": int(_number(race.get("race")) or 0),
        "legacyFlyProbabilityPct": legacy,
        "selectedFlyProbabilityPct": legacy,
        "selectedModel": "legacy",
        "productionWritten": False,
    }
    try:
        race_input, boats, prior_st, order = build_model_input(payload, race)
        result = rc_engine.predict(
            race_input,
            boats,
            prior_st,
            stage="direct",
            exhibition_order=order,
        )
    except (AdapterFallback, KeyError, TypeError, ValueError) as exc:
        return {**base, "status": "fallback", "reason": str(exc), "rc": None}
    if result.get("status") != "ok":
        return {**base, "status": "fallback", "reason": result.get("reason"), "rc": result}
    rc_pct = round(float(result["head_fly_probability"]) * 100, 6)
    rc_complete_pct = round(float(result["complete_fly_probability"]) * 100, 6)
    return {
        **base,
        "status": "ok",
        "reason": "shadow_only",
        "rcHeadFlyProbabilityPct": rc_pct,
        "rcCompleteFlyProbabilityPct": rc_complete_pct,
        "deltaPctPoints": None if legacy is None else round(rc_pct - legacy, 6),
        "attackMap": build_rc1_attack_map(
            boats,
            prior_st,
            order,
            result,
            ((race.get("predictionFinal") or {}).get("meetingFormAudit") or []),
        ),
        "rc": result,
    }


def build_shadow_report(payload: dict[str, Any], target_date: str) -> dict[str, Any]:
    date.fromisoformat(target_date)
    if str(payload.get("date") or "") != target_date:
        raise RuntimeError("source_date_mismatch")
    if payload.get("venueId") not in (None, "wakamatsu") or payload.get("venue") not in (None, "若松", "wakamatsu"):
        raise RuntimeError("wakamatsu_payload_required")
    races = [evaluate_race(payload, race) for race in payload.get("races") or [] if isinstance(race, dict)]
    return {
        "schema": SHADOW_SCHEMA,
        "date": target_date,
        "venue": "wakamatsu",
        "model": MODEL_NAME,
        "mode": "shadow",
        "productionWritten": False,
        "available": sum(row["status"] == "ok" for row in races),
        "fallback": sum(row["status"] == "fallback" for row in races),
        "races": races,
    }


def run_shadow(target_date: str, data_root: Path, output_root: Path) -> dict[str, Any]:
    source_path = data_root / "venues" / "wakamatsu" / f"{target_date.replace('-', '')}.json"
    source_text = source_path.read_text(encoding="utf-8")
    payload = json.loads(source_text)
    report = build_shadow_report(payload, target_date)
    destination = output_root / "wakamatsu" / f"{target_date.replace('-', '')}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if source_path.read_text(encoding="utf-8") != source_text:
        raise RuntimeError("source_json_changed_during_shadow")
    report["sourcePath"] = str(source_path)
    report["shadowPath"] = str(destination)
    return report


def _apply_selected_probability(
    payload: dict[str, Any], report: dict[str, Any]
) -> dict[str, Any]:
    event_type = normalize_event_type(payload.get("eventType"), payload.get("eventLabel"))
    report_by_race = {int(row["race"]): row for row in report["races"]}
    selected_new = 0
    selected_legacy = 0
    for race in payload.get("races") or []:
        if not isinstance(race, dict):
            continue
        final = race.get("predictionFinal")
        if not isinstance(final, dict) or final.get("phase") != "final":
            continue
        row = report_by_race.get(int(_number(race.get("race")) or 0))
        if row is None:
            continue
        existing_comparison = final.get("lane1FlyProbabilityComparison")
        existing_comparison = existing_comparison if isinstance(existing_comparison, dict) else {}
        already_selected_rc1 = (
            final.get("lane1FlyProbabilityModel") == MODEL_NAME
            and existing_comparison.get("selectedModel") == MODEL_NAME
        )
        legacy_model = (
            existing_comparison.get("legacyModel")
            if already_selected_rc1
            else final.get("lane1FlyProbabilityModel")
        ) or "wakamatsu_fly_tickets_v1"
        legacy_probability = (
            existing_comparison.get("legacyFlyProbabilityPct")
            if already_selected_rc1
            else row.get("legacyFlyProbabilityPct")
        )
        legacy_source = final.get("lane1FlyProbabilitySource") or "live"
        if row["status"] == "ok":
            probability = round(float(row["rcHeadFlyProbabilityPct"]), 2)
            final["lane1FlyProbability"] = probability
            final["lane1FlyProbabilityModel"] = MODEL_NAME
            final["lane1FlyProbabilitySource"] = "live"
            final["lane1FlyProbabilityStatus"] = "ok"
            final["lane1FlyProbabilityReason"] = "validated_wakamatsu_fly_v1_rc1"
            selected = MODEL_NAME
            selected_new += 1
        else:
            probability = legacy_probability
            final["lane1FlyProbability"] = probability
            final["lane1FlyProbabilityModel"] = legacy_model
            final["lane1FlyProbabilitySource"] = legacy_source
            final["lane1FlyProbabilityStatus"] = "fallback"
            final["lane1FlyProbabilityReason"] = f"rc1_fallback:{row.get('reason') or 'unknown'}"
            selected = str(legacy_model)
            selected_legacy += 1
        final["lane1FlyLevel"] = fly_level(probability, event_type)
        final["lane1FlyProbabilityDisplayStage"] = "live"
        final["lane1FlyProbabilityIsProvisional"] = False
        final["lane1FlyProbabilityComparison"] = {
            "model": MODEL_NAME,
            "status": row["status"],
            "reason": row.get("reason"),
            "legacyModel": legacy_model,
            "legacyFlyProbabilityPct": legacy_probability,
            "rcHeadFlyProbabilityPct": row.get("rcHeadFlyProbabilityPct"),
            "rcCompleteFlyProbabilityPct": row.get("rcCompleteFlyProbabilityPct"),
            "deltaPctPoints": (
                existing_comparison.get("deltaPctPoints")
                if already_selected_rc1
                else row.get("deltaPctPoints")
            ),
            "selectedModel": selected,
        }
        if row["status"] == "ok" and isinstance(row.get("attackMap"), dict):
            final["wakamatsuAttack"] = deepcopy(row["attackMap"])
        else:
            final.pop("wakamatsuAttack", None)
        if (race.get("prediction") or {}).get("phase") == "final":
            race["prediction"] = deepcopy(final)
    payload["preds"] = {
        str(int(_number(race.get("race")) or 0)): race.get("prediction")
        for race in payload.get("races") or []
        if isinstance(race, dict)
    }
    report["selectedNewModel"] = selected_new
    report["selectedLegacyFallback"] = selected_legacy
    return payload


def run_production(target_date: str, data_root: Path, output_root: Path) -> dict[str, Any]:
    dated_path = data_root / "venues" / "wakamatsu" / f"{target_date.replace('-', '')}.json"
    latest_path = dated_path.with_name("latest.json")
    payload = load_json(dated_path)
    report = build_shadow_report(payload, target_date)
    destination = output_root / "wakamatsu" / f"{target_date.replace('-', '')}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    published = _apply_selected_probability(payload, report)
    atomic_write_json(dated_path, published)
    latest_updated = False
    if latest_path.is_file():
        latest = load_json(latest_path)
        if latest.get("date") == target_date:
            atomic_write_json(latest_path, published)
            latest_updated = True
    report.update(
        {
            "sourcePath": str(dated_path),
            "comparisonLogPath": str(destination),
            "productionWritten": True,
            "latestUpdated": latest_updated,
        }
    )
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--data-root", default="data")
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    data_root = Path(args.data_root)
    output_root = Path(args.output_root)
    runner = run_production if args.publish else run_shadow
    report = runner(
        args.date,
        data_root if data_root.is_absolute() else REPO_ROOT / data_root,
        output_root if output_root.is_absolute() else REPO_ROOT / output_root,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
