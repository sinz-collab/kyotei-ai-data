"""Independent Omura lane-1 fly / attack evaluator.

This module is deliberately isolated from the production probability, SAB and
ticket engines.  Its coefficients are research candidates, not calibrated
production constants.  The output carries that status so a provisional
estimate cannot be mistaken for a verified model probability.
"""

from __future__ import annotations

import itertools
import math
from copy import deepcopy
from typing import Any


MODEL_VERSION = "omura_attack_independent_v1_candidate_20261207"
GRADE = {"A1": 100.0, "A2": 72.0, "B1": 44.0, "B2": 24.0}
NEUTRAL = 50.0


def _number(value: Any, default: float | None = None) -> float | None:
    if value in (None, "", "-", "－"):
        return default
    try:
        number = float(str(value).replace("%", "").replace("着", "").strip())
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def _mean(values: list[float], default: float = NEUTRAL) -> float:
    return sum(values) / len(values) if values else default


def _weighted(parts: list[tuple[float | None, float]]) -> tuple[float, list[str]]:
    missing = [str(index) for index, (value, _) in enumerate(parts) if value is None]
    if not parts:
        return NEUTRAL, missing
    neutralized = [(NEUTRAL if value is None else value, weight) for value, weight in parts]
    total = sum(weight for _, weight in neutralized)
    return sum(float(value) * weight for value, weight in neutralized) / total, missing


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, value))))


def _st_score(value: float | None) -> float | None:
    if value is None or not 0.0 <= value <= 0.40:
        return None
    return _clamp(50.0 + (0.17 - value) * 300.0)


def _rate_score(value: Any, low: float, high: float) -> float | None:
    number = _number(value)
    if number is None:
        return None
    return _clamp((number - low) * 100.0 / max(0.001, high - low))


def _ratio(value: Any) -> float | None:
    number = _number(value)
    if number is None:
        return None
    return number / 100.0 if number > 1.0 else number


def _valid_meeting_runs(racer: dict[str, Any]) -> list[dict[str, Any]]:
    rows = racer.get("season_runs") or []
    return [row for row in rows if isinstance(row, dict)]


def _meeting_features(racer: dict[str, Any], day_no: int) -> dict[str, Any]:
    runs = _valid_meeting_runs(racer)
    starts = []
    finishes = []
    for row in runs:
        st = _number(row.get("st"))
        if st is not None and 0.0 <= st <= 0.40:
            starts.append(st)
        finish = _number(row.get("finish"))
        if finish is not None and 1 <= finish <= 6:
            finishes.append(int(finish))

    national_st = _number(racer.get("avg_st"))
    course = int(_number(racer.get("actual_course") or racer.get("entry_course") or racer.get("lane"), 0) or 0)
    official = racer.get("official_course_st_3m") or {}
    recent = (racer.get("recent_course_6m_by_course") or {}).get(str(course), {})
    course_st = None
    course_st_starts = 0
    if int(_number(official.get("course"), course) or course) == course:
        course_st = _number(official.get("average_st"))
        course_st_starts = int(_number(official.get("starts"), 0) or 0)
    if course_st is None:
        course_st = _number(recent.get("average_st"))
        course_st_starts = int(_number(recent.get("starts"), 0) or 0)

    normal_parts = []
    if national_st is not None:
        normal_parts.append((national_st, 1.0))
    if course_st is not None:
        reliability = course_st_starts / (course_st_starts + 6.0)
        normal_parts.append((course_st, 0.35 + 0.65 * reliability))
    normal_st = (
        sum(value * weight for value, weight in normal_parts) / sum(weight for _, weight in normal_parts)
        if normal_parts else None
    )
    meeting_st = _mean(starts, default=normal_st if normal_st is not None else 0.17) if starts else None
    # Day one has no meeting evidence. Later days shrink meeting ST toward the
    # normal/course baseline according to valid run count.
    if day_no <= 1 or not starts:
        fused_st = normal_st
        meeting_weight = 0.0
    elif normal_st is None:
        fused_st = meeting_st
        meeting_weight = 1.0
    else:
        meeting_weight = len(starts) / (len(starts) + 4.0)
        fused_st = normal_st * (1.0 - meeting_weight) + float(meeting_st) * meeting_weight

    finish_points = {1: 100.0, 2: 82.0, 3: 66.0, 4: 48.0, 5: 32.0, 6: 18.0}
    form = _mean([finish_points[value] for value in finishes]) if finishes else NEUTRAL
    return {
        "validStRuns": len(starts),
        "validFinishRuns": len(finishes),
        "nationalSt": national_st,
        "courseSt": course_st,
        "meetingAverageSt": meeting_st,
        "fusedSt": fused_st,
        "meetingWeight": round(meeting_weight, 4),
        "formScore": round(form, 2),
        "dayOneUsesNormalSt": day_no <= 1,
    }


def _course_features(racer: dict[str, Any], course: int) -> tuple[float | None, dict[str, Any]]:
    row = (racer.get("recent_course_6m_by_course") or {}).get(str(course))
    if not isinstance(row, dict):
        row = racer.get("recent_course_6m") or {}
    starts = int(_number(row.get("starts"), 0) or 0)
    aptitude = _number(row.get("aptitude_score"))
    win = _ratio(row.get("win_rate"))
    top3 = _ratio(row.get("top3_rate"))
    raw_parts = []
    if aptitude is not None:
        raw_parts.append((aptitude, 0.45))
    if win is not None:
        raw_parts.append((_clamp(win * 180.0 + 25.0), 0.25))
    if top3 is not None:
        raw_parts.append((_clamp(top3 * 100.0), 0.30))
    raw = _weighted(raw_parts)[0] if raw_parts else None
    reliability = starts / (starts + 8.0)
    score = None if raw is None else NEUTRAL + (raw - NEUTRAL) * reliability
    return score, {"starts": starts, "reliability": round(reliability, 4), "rawScore": raw}


def _technique_score(racer: dict[str, Any], course: int) -> float | None:
    candidates = []
    if course == 1:
        candidates.extend([racer.get("boaters_escape_rate")])
    elif course == 2:
        candidates.extend([racer.get("boaters_sashi_rate"), racer.get("boaters_makuri_rate")])
    else:
        candidates.extend([racer.get("boaters_makuri_rate"), racer.get("boaters_makuri_sashi_rate")])
    rates = [_number(value) for value in candidates]
    rates = [value for value in rates if value is not None]
    course_row = (racer.get("recent_course_6m_by_course") or {}).get(str(course), {})
    kimarite = course_row.get("kimarite") or {}
    starts = int(_number(course_row.get("starts"), 0) or 0)
    if starts > 0:
        if course == 1:
            wins = _number(kimarite.get("逃げ"), 0) or 0
        elif course == 2:
            wins = (_number(kimarite.get("差し"), 0) or 0) + (_number(kimarite.get("まくり"), 0) or 0)
        else:
            wins = (_number(kimarite.get("まくり"), 0) or 0) + (_number(kimarite.get("まくり差し"), 0) or 0)
        rates.append(wins / starts * 100.0)
    if not rates:
        return None
    return _clamp(_mean(rates) * 2.5)


def _motor_score(racer: dict[str, Any]) -> float | None:
    recent = racer.get("motor_recent") or {}
    parts = [
        (_rate_score(recent.get("top2_rate"), 15.0, 55.0), 0.35),
        (_rate_score(recent.get("top3_rate"), 30.0, 75.0), 0.25),
        (_rate_score(racer.get("motor_2"), 20.0, 50.0), 0.25),
        (_rate_score(racer.get("motor_3"), 35.0, 70.0), 0.15),
    ]
    return _weighted(parts)[0] if any(value is not None for value, _ in parts) else None


def _entry_order(race: dict[str, Any], racers: list[dict[str, Any]]) -> list[int]:
    live = race.get("live") or {}
    direct = live.get("direct") or race.get("weather") or {}
    order = [int(value) for value in direct.get("actual_entry") or [] if int(value) in range(1, 7)]
    if sorted(order) == list(range(1, 7)):
        return order
    by_course = sorted(
        racers,
        key=lambda row: int(_number(row.get("actual_course") or row.get("entry_course") or row.get("lane"), 9) or 9),
    )
    order = [int(row["lane"]) for row in by_course]
    return order if sorted(order) == list(range(1, 7)) else list(range(1, 7))


def _rank_scores(entries: dict[int, dict[str, Any]], key: str) -> dict[int, float]:
    values = {lane: _number(row.get(key)) for lane, row in entries.items()}
    valid = sorted((value, lane) for lane, value in values.items() if value is not None)
    if not valid:
        return {lane: NEUTRAL for lane in entries}
    ranks = {lane: index for index, (_, lane) in enumerate(valid)}
    denominator = max(1, len(valid) - 1)
    return {lane: (100.0 - ranks[lane] * 100.0 / denominator) if lane in ranks else NEUTRAL for lane in entries}


def _live_adjustments(race: dict[str, Any], boats: dict[int, dict[str, Any]]) -> dict[str, Any]:
    live = race.get("live") or {}
    exhibition_rows = {
        int(row.get("lane")): row for row in (live.get("exhibition") or {}).get("entries") or []
        if int(_number(row.get("lane"), 0) or 0) in range(1, 7)
    }
    original_rows = {
        int(row.get("lane")): row for row in (live.get("original_exhibition") or live.get("original") or {}).get("entries") or []
        if int(_number(row.get("lane"), 0) or 0) in range(1, 7)
    }
    st_scores = {}
    for lane, boat in boats.items():
        shown = _number((exhibition_rows.get(lane) or {}).get("start_time"))
        fused = boat["stFusion"].get("fusedSt")
        if shown is None or shown < -0.20 or shown > 0.40 or fused is None:
            st_scores[lane] = NEUTRAL
        else:
            st_scores[lane] = _clamp(50.0 + (float(fused) - shown) * 220.0)
    straight = _rank_scores(original_rows, "straight_time")
    turn = _rank_scores(original_rows, "turn_time")
    lap = _rank_scores(original_rows, "lap_time")
    exhibition = _rank_scores(exhibition_rows, "exhibition_time")

    weather = live.get("direct") or race.get("weather") or {}
    wind = _number(weather.get("wind_speed"), 0.0) or 0.0
    wave = _number(weather.get("wave_height"), 0.0) or 0.0
    tide = race.get("tide") or {}
    tide_note = tide.get("phase") or tide.get("direction") or "unknown"
    environment_strength = _clamp((wind - 3.0) * 4.0 + (wave - 3.0) * 2.0, 0.0, 24.0)

    by_lane = {}
    for lane in boats:
        composite = _weighted([
            (st_scores.get(lane), 0.28),
            (straight.get(lane), 0.24),
            (turn.get(lane), 0.20),
            (lap.get(lane), 0.18),
            (exhibition.get(lane), 0.10),
        ])[0]
        # Candidate-only, deliberately capped. Environmental direction is not
        # claimed as calibrated; it widens outside pressure slightly.
        delta = (composite - NEUTRAL) * 0.12
        if boats[lane]["entryCourse"] >= 3:
            delta += environment_strength * 0.08
        elif boats[lane]["entryCourse"] == 1:
            delta -= environment_strength * 0.08
        by_lane[lane] = {
            "exhibitionSt": round(st_scores.get(lane, NEUTRAL), 2),
            "straight": round(straight.get(lane, NEUTRAL), 2),
            "turn": round(turn.get(lane, NEUTRAL), 2),
            "lap": round(lap.get(lane, NEUTRAL), 2),
            "composite": round(composite, 2),
            "candidateDelta": round(_clamp(delta, -8.0, 8.0), 2),
        }
    return {
        "status": "applied_candidate" if exhibition_rows else "unavailable",
        "coefficientStatus": "unverified_research_candidate",
        "confirmedCoefficientUsed": False,
        "inputs": ["exhibition_st", "straight", "turn", "lap", "tide", "wind", "wave"],
        "windMps": wind,
        "waveCm": wave,
        "tide": tide_note,
        "environmentStrength": round(environment_strength, 2),
        "boats": {str(lane): value for lane, value in by_lane.items()},
    }


def evaluate_omura_attack(payload: dict[str, Any], race: dict[str, Any], stage: str = "morning") -> dict[str, Any]:
    """Return an independent, non-mutating Omura attack evaluation."""
    if payload.get("venueId") != "omura" and payload.get("venue") not in ("omura", "大村"):
        raise ValueError("omura_attack_evaluator_accepts_omura_only")
    source_racers = race.get("racers") or race.get("entries") or []
    if len(source_racers) != 6:
        raise ValueError("omura_attack_requires_six_racers")
    racers = deepcopy(source_racers)
    day_no = int(_number(race.get("eventDay") or (race.get("race_meta") or {}).get("day_no") or payload.get("eventDay"), 1) or 1)
    order = _entry_order(race, racers)
    course_by_lane = {lane: course for course, lane in enumerate(order, 1)}

    boats: dict[int, dict[str, Any]] = {}
    missing_fields: list[str] = []
    for racer in racers:
        lane = int(racer["lane"])
        course = course_by_lane[lane]
        st_fusion = _meeting_features(racer, day_no)
        course_score, course_meta = _course_features(racer, course)
        components = {
            "nationalAbility": _rate_score(racer.get("nat_win"), 3.0, 8.0),
            "grade": GRADE.get(str(racer.get("class") or racer.get("grade") or "")),
            "courseAptitude": course_score,
            "technique": _technique_score(racer, course),
            "start": _st_score(st_fusion.get("fusedSt")),
            "meetingForm": st_fusion["formScore"],
            "motor": _motor_score(racer),
        }
        for key, value in components.items():
            if value is None:
                missing_fields.append(f"lane{lane}.{key}")
        attack, _ = _weighted([
            (components["nationalAbility"], 0.18), (components["grade"], 0.10),
            (components["courseAptitude"], 0.16), (components["technique"], 0.19),
            (components["start"], 0.17), (components["meetingForm"], 0.08),
            (components["motor"], 0.12),
        ])
        wall, _ = _weighted([
            (components["start"], 0.30), (components["nationalAbility"], 0.20),
            (components["grade"], 0.12), (components["courseAptitude"], 0.16),
            (components["meetingForm"], 0.10), (components["motor"], 0.12),
        ])
        boats[lane] = {
            "lane": lane,
            "entryCourse": course,
            "name": racer.get("name") or "",
            "components": {key: round(value if value is not None else NEUTRAL, 2) for key, value in components.items()},
            "attackBase": round(attack, 2),
            "wallBase": round(wall, 2),
            "stFusion": st_fusion,
            "courseEvidence": course_meta,
        }

    live = _live_adjustments(race, boats) if stage == "final" else {
        "status": "not_used_at_morning_stage",
        "coefficientStatus": "unverified_research_candidate",
        "confirmedCoefficientUsed": False,
        "boats": {},
    }
    for lane, boat in boats.items():
        delta = _number((live.get("boats") or {}).get(str(lane), {}).get("candidateDelta"), 0.0) or 0.0
        boat["attack"] = round(_clamp(boat["attackBase"] + delta), 2)
        boat["wall"] = round(_clamp(boat["wallBase"] + delta * 0.55), 2)

    # All six boats produce C(6,2)=15 comparisons. Attack candidates remain
    # lanes 2..6, while pairs involving lane 1 supply defense/survival evidence.
    comparisons = []
    for inside_course, outside_course in itertools.combinations(range(1, 7), 2):
        inside_lane, outside_lane = order[inside_course - 1], order[outside_course - 1]
        inside, outside = boats[inside_lane], boats[outside_lane]
        edge = outside["attack"] - inside["wall"]
        comparisons.append({
            "insideLane": inside_lane,
            "insideCourse": inside_course,
            "outsideLane": outside_lane,
            "outsideCourse": outside_course,
            "attackWallEdge": round(edge, 2),
            "outsideAdvantage": round(_sigmoid(edge / 12.0) * 100.0, 2),
        })

    candidates = []
    for lane in order:
        course = course_by_lane[lane]
        if lane == 1:
            continue
        inner_lanes = order[: course - 1]
        duel_scores = [
            _sigmoid((boats[lane]["attack"] - boats[inner]["wall"]) / 12.0) * 100.0
            for inner in inner_lanes
        ]
        breakthrough = _mean(duel_scores)
        followers = order[course:]
        linked = []
        for follower in followers:
            compatibility = 100.0 - abs(boats[follower]["components"]["start"] - boats[lane]["components"]["start"])
            score = _weighted([(boats[follower]["attack"], 0.55), (_clamp(compatibility), 0.45)])[0]
            if score >= 50.0:
                linked.append((follower, score))
        linkage = _mean([score for _, score in linked]) if linked else NEUTRAL
        strength = _weighted([(boats[lane]["attack"], 0.48), (breakthrough, 0.38), (linkage, 0.14)])[0]
        ability_core = _mean([
            boats[lane]["components"]["nationalAbility"], boats[lane]["components"]["grade"],
            boats[lane]["components"]["courseAptitude"], boats[lane]["components"]["technique"],
        ])
        motor = boats[lane]["components"]["motor"]
        if linkage >= max(ability_core, motor) + 4.0:
            attack_type = "linked_attack"
        elif motor >= ability_core + 6.0:
            attack_type = "motor_breakthrough"
        else:
            attack_type = "ability_breakthrough"
        boats[lane].update({
            "breakthrough": round(breakthrough, 2),
            "linkage": round(linkage, 2),
            "linkedLanes": [item[0] for item in sorted(linked, key=lambda item: item[1], reverse=True)],
            "attackType": attack_type,
            "candidateStrength": round(strength, 2),
            "innerBoatsEvaluated": inner_lanes,
        })
        candidates.append((strength, lane))

    candidates.sort(reverse=True)
    primary_lane = candidates[0][1]
    primary = boats[primary_lane]
    linked_lanes = primary.get("linkedLanes") or []
    linked_lane = linked_lanes[0] if linked_lanes else None

    lane1 = boats[1]
    racer1 = next(row for row in racers if int(row["lane"]) == 1)
    vulnerability = _mean([
        _number(racer1.get("boaters_sashare_rate"), 20.0) or 20.0,
        _number(racer1.get("boaters_makurare_rate"), 15.0) or 15.0,
        _number(racer1.get("boaters_makurare_zashi_rate"), 15.0) or 15.0,
    ])
    escape = _rate_score(racer1.get("boaters_escape_rate"), 30.0, 75.0)
    defense, _ = _weighted([
        (lane1["components"]["nationalAbility"], 0.16), (lane1["components"]["grade"], 0.10),
        (lane1["components"]["courseAptitude"], 0.18), (lane1["components"]["start"], 0.17),
        (escape, 0.17), (lane1["components"]["meetingForm"], 0.10),
        (lane1["components"]["motor"], 0.12),
    ])
    defense = _clamp(defense - max(0.0, vulnerability - 20.0) * 0.35)
    wall_chain = _mean([boats[lane]["wall"] for lane in order[1:primary["entryCourse"] - 1]], default=NEUTRAL)
    survival = _weighted([(defense, 0.70), (wall_chain, 0.30)])[0]
    pressure = primary["candidateStrength"]
    head = _sigmoid(-0.90 + (pressure - defense) / 18.0 + (NEUTRAL - wall_chain) / 90.0) * 100.0
    complete_ratio = _sigmoid(-1.25 + (pressure - survival) / 22.0)
    complete = min(head, head * complete_ratio)

    output_boats = []
    for lane in order:
        row = boats[lane]
        output_boats.append({key: value for key, value in row.items() if key != "stFusion"} | {"stFusion": row["stFusion"]})

    return {
        "status": "complete",
        "stage": stage,
        "modelVersion": MODEL_VERSION,
        "scope": "omura_only_independent",
        "estimateStatus": "provisional_unverified_coefficients",
        "headFlyProbability": round(_clamp(head), 1),
        "completeFlyProbability": round(_clamp(complete, 0.0, head), 1),
        "primaryAttacker": primary_lane,
        "linkedAttacker": linked_lane,
        "primaryAttackType": primary["attackType"],
        "lane1Defense": round(defense, 1),
        "lane1Survival": round(survival, 1),
        "entryOrder": order,
        "pairComparisonCount": len(comparisons),
        "pairComparisons": comparisons,
        "boats": output_boats,
        "lastMinuteCorrection": live,
        "dataQuality": {
            "missingFields": missing_fields,
            "missingPolicy": "neutral_50",
            "completeInputRatio": round(1.0 - len(missing_fields) / 42.0, 4),
        },
        "conditionStatus": {
            "verified": [
                "omura_scope_gate", "actual_entry_permutation", "fifteen_pair_comparisons",
                "all_inner_boats_evaluated", "day1_normal_st", "meeting_st_effective_run_shrinkage",
                "missing_neutral", "probability_bounds", "complete_not_above_head", "existing_engine_isolation",
            ],
            "unverified": [
                "feature_weights", "logistic_probability_mapping", "exhibition_correction",
                "straight_turn_lap_correction", "tide_wind_wave_correction",
            ],
        },
    }
