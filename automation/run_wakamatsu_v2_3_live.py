from __future__ import annotations

import argparse
import json
from itertools import permutations
import math
import subprocess
import sys
from datetime import date
from pathlib import Path

from publish_wakamatsu_v3 import mark_live_v3_unavailable, publish_v3
from wakamatsu_live_guard import LIVE_KINDS, missing_lap, raw_live_root, read_wrapper, reduced_live_eligible

from wakamatsu_v2_3_adjustments import ENGINE_ID, ENGINE_VERSION
from wakamatsu_fly_tickets_v1 import (
    METHOD as FLY_METHOD,
    MODEL_VERSION as FLY_MODEL_VERSION,
    PROBABILITY_CALIBRATION,
    PROBABILITY_METHOD,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
FINAL_PREDICTION_STAGE = {
    "label": "本予想",
    "badge": "本予想",
    "statusText": "直前・展示・オリ展示を反映して若松v2.3で再精査済み",
    "color": "green",
}
MORNING_FLY_SOURCES = frozenset({"morning", "morning_provisional"})
LIVE_PENDING_V3_SOURCE = "live_pending_v3"


def load_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"json_object_required: {path}")
    return value


def is_complete_live_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        wrapper = load_json(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return wrapper.get("complete") is True and wrapper.get("status") == "complete"


def complete_live_races(data_root: Path, target_date: str) -> list[int]:
    # Match the actual source used by merge_live_files (including VPS raw data).
    live_root = raw_live_root(data_root) / target_date / "wakamatsu"
    dated = read_wrapper(data_root / "venues" / "wakamatsu" / f"{target_date.replace('-', '')}.json")
    deadlines = {race.get("race"): race.get("deadline") for race in dated.get("races") or []}
    if not live_root.is_dir():
        return []
    races = []
    for race_dir in live_root.iterdir():
        if not race_dir.is_dir() or not race_dir.name.isdigit():
            continue
        race_no = int(race_dir.name)
        if 1 <= race_no <= 12 and all(
            is_complete_live_file(race_dir / filename)
            for filename in ("direct.json", "exhibition.json", "original_exhibition.json")
        ):
            documents = {name: read_wrapper(race_dir / f"{name}.json") for name in LIVE_KINDS}
            if missing_lap(documents["original_exhibition"].get("data") or {}) and not reduced_live_eligible(
                documents, target_date, deadlines.get(race_no), race_no,
            ):
                continue
            races.append(race_no)
    return sorted(races)


def probability_changes(pre: dict, final: dict) -> dict:
    return {
        str(lane): {
            finish: round(
                float((final.get(finish) or {}).get(str(lane)) or 0.0)
                - float((pre.get(finish) or {}).get(str(lane)) or 0.0),
                2,
            )
            for finish in ("win", "second", "third")
        }
        for lane in range(1, 7)
    }


def validate_fly_prediction(
    prediction: dict,
    source: str,
    race_no: int,
    *,
    allow_live_pending_v3: bool = False,
) -> dict:
    fly = prediction.get("flyPrediction")
    if not isinstance(fly, dict):
        raise RuntimeError(f"wakamatsu_fly_prediction_missing: race={race_no} source={source}")
    required = {
        "modelVersion": FLY_MODEL_VERSION,
        "method": FLY_METHOD,
        "probabilityMethod": PROBABILITY_METHOD,
        "probabilityCalibration": PROBABILITY_CALIBRATION,
        "status": "complete",
        "probabilityStatus": "complete",
        "candidateCount": 100,
        "normalizationCandidateCount": 120,
    }
    actual_source = fly.get("source")
    if source == "morning":
        allowed_sources = MORNING_FLY_SOURCES
    elif source == "live" and allow_live_pending_v3:
        allowed_sources = frozenset({"live", LIVE_PENDING_V3_SOURCE})
    else:
        allowed_sources = frozenset({source})
    if actual_source not in allowed_sources:
        raise RuntimeError(
            f"wakamatsu_fly_schema_invalid: race={race_no} source={source} "
            f"field=source actual={actual_source!r} expected_one_of={sorted(allowed_sources)!r}"
        )
    for key, expected in required.items():
        if fly.get(key) != expected:
            raise RuntimeError(
                f"wakamatsu_fly_schema_invalid: race={race_no} source={source} "
                f"field={key} actual={fly.get(key)!r} expected={expected!r}"
            )

    candidates = []
    for head in range(1, 7):
        for second_lane, third_lane in permutations(
            (lane for lane in range(1, 7) if lane != head), 2
        ):
            try:
                score = (
                    float(prediction["win"][str(head)])
                    * float(prediction["second"][str(second_lane)])
                    * float(prediction["third"][str(third_lane)])
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"wakamatsu_fly_rates_invalid: race={race_no} source={source}"
                ) from exc
            candidates.append(((head, second_lane, third_lane), score))
    denominator = sum(score for _, score in candidates)
    if not math.isfinite(denominator) or denominator <= 0:
        raise RuntimeError(
            f"wakamatsu_fly_denominator_invalid: race={race_no} source={source}"
        )
    if not math.isclose(
        float(fly.get("normalizationScoreTotal") or 0), denominator, rel_tol=1e-12
    ):
        raise RuntimeError(
            f"wakamatsu_fly_denominator_mismatch: race={race_no} source={source}"
        )

    expected = sorted(
        (item for item in candidates if item[0][0] != 1),
        key=lambda item: (-item[1], item[0]),
    )[:10]
    tickets = fly.get("tickets") or []
    if len(tickets) != 10:
        raise RuntimeError(
            f"wakamatsu_fly_ticket_count_invalid: race={race_no} source={source}"
        )
    for ticket, (combo, score) in zip(tickets, expected):
        combo_text = "-".join(map(str, combo))
        probability = ticket.get("probability")
        if ticket.get("combo") != combo_text or not math.isclose(
            float(ticket.get("score")), score, rel_tol=1e-12
        ):
            raise RuntimeError(
                f"wakamatsu_fly_ranking_changed: race={race_no} source={source}"
            )
        if probability is None or not math.isclose(
            float(probability), score / denominator * 100, rel_tol=1e-12
        ):
            raise RuntimeError(
                f"wakamatsu_fly_probability_invalid: race={race_no} "
                f"source={source} combo={combo_text}"
            )
    return {
        "source": actual_source,
        "normalizationCandidateCount": len(candidates),
        "normalizationProbabilityTotal": sum(
            score / denominator * 100 for _, score in candidates
        ),
        "tickets": [ticket["combo"] for ticket in tickets],
        "probabilities": [ticket["probability"] for ticket in tickets],
    }


def validate_published_data(data_root: Path, target_date: str, expected_races: list[int]) -> dict:
    dated_path = data_root / "venues" / "wakamatsu" / f"{target_date.replace('-', '')}.json"
    payload = load_json(dated_path)
    latest_path = data_root / "venues" / "wakamatsu" / "latest.json"
    latest = load_json(latest_path)
    if latest != payload:
        raise RuntimeError("wakamatsu_dated_latest_mismatch")
    if payload.get("engine") != ENGINE_ID or payload.get("engineVersion") != ENGINE_VERSION:
        raise RuntimeError("unexpected_wakamatsu_v23_engine")
    races_by_number = {int(race.get("race") or 0): race for race in payload.get("races") or []}
    reports = []
    for race_no in expected_races:
        race = races_by_number.get(race_no) or {}
        pre, final, active = race.get("predictionPre"), race.get("predictionFinal"), race.get("prediction")
        if not all(isinstance(value, dict) for value in (pre, final, active)):
            raise RuntimeError(f"wakamatsu_prediction_missing: {race_no}")
        if active != final or final.get("phase") != "final":
            raise RuntimeError(f"active_prediction_not_final: {race_no}")
        if final.get("engine") != ENGINE_ID or final.get("engineVersion") != ENGINE_VERSION:
            raise RuntimeError(f"prediction_final_engine_invalid: {race_no}")
        if final.get("predictionStage") != FINAL_PREDICTION_STAGE:
            raise RuntimeError(f"prediction_stage_not_final: {race_no}")
        for finish in ("win", "second", "third"):
            total = sum(float(value) for value in (final.get(finish) or {}).values())
            if abs(total - 100.0) > 0.02:
                raise RuntimeError(f"probability_sum_invalid: race={race_no} finish={finish} total={total}")
        review = final.get("probabilityReview") or {}
        if final.get("probabilityReviewStatus") != "reviewed" or len(review) != 6:
            raise RuntimeError(f"wakamatsu_probability_review_missing: {race_no}")
        for lane in range(1, 7):
            key = str(lane)
            row = review.get(key) or {}
            expected = {
                "morningWin": round(float(pre["win"][key]), 1),
                "morningSecond": round(float(pre["second"][key]), 1),
                "morningThird": round(float(pre["third"][key]), 1),
                "win": round(float(final["win"][key]), 1),
                "second": round(float(final["second"][key]), 1),
                "third": round(float(final["third"][key]), 1),
            }
            expected.update({
                "deltaWin": round(float(final["win"][key]) - float(pre["win"][key]), 1),
                "deltaSecond": round(float(final["second"][key]) - float(pre["second"][key]), 1),
                "deltaThird": round(float(final["third"][key]) - float(pre["third"][key]), 1),
            })
            if any(row.get(field) != value for field, value in expected.items()):
                raise RuntimeError(
                    f"wakamatsu_probability_review_invalid: race={race_no} lane={lane}"
                )
        tickets = final.get("tickets") or []
        combos = [ticket.get("combo") for ticket in tickets]
        if len(tickets) != 10 or len(set(combos)) != 10:
            raise RuntimeError(f"wakamatsu_ticket_count_invalid: {race_no}")
        if (final.get("diagnostics") or {}).get("oddsUsedForPrediction") is not False:
            raise RuntimeError(f"odds_prediction_guard_failed: {race_no}")
        morning_fly = validate_fly_prediction(pre, "morning", race_no)
        # apply_wakamatsu_fly_v1 writes this exact marker while the saved LIVE
        # prediction is waiting for v3.  It is accepted only at this pre-publish
        # boundary; publish_v3 must replace it with the canonical "live" source.
        live_fly = validate_fly_prediction(
            final,
            "live",
            race_no,
            allow_live_pending_v3=True,
        )
        reports.append({
            "race": race_no,
            "engine": final.get("engine"),
            "win": final.get("win"),
            "second": final.get("second"),
            "third": final.get("third"),
            "sab": final.get("sab"),
            "tickets": combos,
            "morningFlyPrediction": morning_fly,
            "liveFlyPrediction": live_fly,
            "probabilityChanges": probability_changes(pre, final),
        })
    return {
        "date": target_date,
        "venue": "wakamatsu",
        "engine": payload.get("engine"),
        "engineVersion": payload.get("engineVersion"),
        "completeLiveRaces": expected_races,
        "races": reports,
    }


def run_pipeline(target_date: str, data_root: Path, python_executable: str = sys.executable) -> dict:
    try:
        date.fromisoformat(target_date)
    except ValueError as exc:
        raise RuntimeError(f"invalid_date: {target_date}") from exc
    resolved = (data_root if data_root.is_absolute() else REPO_ROOT / data_root).resolve()
    dated_path = resolved / "venues" / "wakamatsu" / f"{target_date.replace('-', '')}.json"
    if not dated_path.is_file():
        raise FileNotFoundError(dated_path)
    races = complete_live_races(resolved, target_date)
    if not races:
        return {"date": target_date, "venue": "wakamatsu", "status": "no_complete_live_races", "completeLiveRaces": [], "races": []}
    for command in (
        [python_executable, str(REPO_ROOT / "automation" / "apply_wakamatsu_v2_3.py"), "--date", target_date, "--data-root", str(resolved)],
        [python_executable, str(REPO_ROOT / "automation" / "build_site_data.py"), "--date", target_date, "--data-root", str(resolved), "--live-venue", "wakamatsu"],
    ):
        subprocess.run(command, cwd=REPO_ROOT, check=True)
    existing_report = validate_published_data(resolved, target_date, races)
    try:
        v3_report = publish_v3(target_date, resolved)
    except Exception as exc:
        v3_report = mark_live_v3_unavailable(
            target_date,
            resolved,
            f"v3_pipeline_error:{type(exc).__name__}",
        )
    return {**existing_report, "wakamatsuV3": v3_report}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--data-root", default="data")
    args = parser.parse_args()
    print(json.dumps(run_pipeline(args.date, Path(args.data_root)), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
