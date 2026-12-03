from __future__ import annotations

import argparse
import copy
import json
import math
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path


DATES = ("20261127", "20261128", "20261129", "20261130")
FLY_ATTACK_RATE_KEYS = (
    "boaters_sashare_rate", "boaters_sashi_rate", "boaters_makurare_rate",
    "boaters_makuri_rate", "boaters_makurare_zashi_rate", "boaters_makuri_sashi_rate",
)


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _pre_deadline(document, race_date, deadline):
    if not document or document.get("complete") is not True or document.get("status") != "complete":
        return False
    fetched = datetime.fromisoformat(str(document.get("fetched_at")))
    cutoff = datetime.fromisoformat(f"{race_date}T{deadline}:00+09:00")
    return fetched <= cutoff


def _payout(result):
    digits = re.sub(r"\D", "", str((result.get("data") or {}).get("payout3t") or ""))
    return int(digits) if digits else 0


def _context(payload, race):
    weather = race.get("weather") or (race.get("live") or {}).get("weather") or {}
    tide = race.get("tide") or payload.get("tide") or {}
    return {
        "wind_speed": weather.get("wind_speed", weather.get("wind")),
        "wind_direction": weather.get("wind_direction", weather.get("windDirection")),
        "wave_height": weather.get("wave_height", weather.get("wave")),
        "tide_phase": race.get("tide_phase") or tide.get("phase") or tide.get("label"),
        "tide_type": tide.get("tideType") or tide.get("tide_type") or tide.get("type"),
        "event_day": race.get("eventDay") or payload.get("eventDay"),
        "prediction_date": payload.get("date"),
    }


def _fly_racers(racers):
    sanitized = copy.deepcopy(racers)
    for racer in sanitized:
        for key in FLY_ATTACK_RATE_KEYS:
            value = racer.get(key)
            if value is None or value == "":
                continue
            try:
                usable = math.isfinite(float(value))
            except (TypeError, ValueError, OverflowError):
                usable = False
            if not usable:
                racer.pop(key)
    return sanitized


def run_single(engine_dir, source_root, saved_venue_root=None):
    sys.path.insert(0, str(engine_dir))
    from toda_fly_prediction_v5 import build_fly_prediction
    from toda_live_review_v5 import apply_live_review
    from toda_prediction_engine_v5 import ENGINE_ID, TodaPredictionEngineV5

    engine = TodaPredictionEngineV5(engine_dir / "master_json")
    rows = []
    excluded = []
    for compact in DATES:
        payload_path = source_root / "runtime" / "morning" / "venues" / "toda" / f"{compact}.json"
        payload = _load(payload_path)
        saved_payload = _load(saved_venue_root / f"{compact}.json") if saved_venue_root else payload
        saved_races = {int(item["race"]): item for item in saved_payload["races"]}
        race_date = payload["date"]
        for race in payload["races"]:
            race_no = int(race["race"])
            saved_prediction = (saved_races.get(race_no) or {}).get("prediction") or {}
            if saved_prediction.get("status") != "ready" or not saved_prediction.get("probabilities"):
                excluded.append({
                    "date": race_date,
                    "race": race_no,
                    "reason": "not_in_saved_45_races",
                })
                continue
            live_root = source_root / "data" / "live" / race_date / "toda" / f"{race_no:02d}"
            result_path = live_root / "result.json"
            if not result_path.is_file():
                excluded.append({"date": race_date, "race": race_no, "reason": "result_missing"})
                continue
            result = _load(result_path)
            order = (result.get("data") or {}).get("order") or []
            if result.get("complete") is not True or len(order) < 3 or _payout(result) <= 0:
                excluded.append({"date": race_date, "race": race_no, "reason": "result_invalid_or_cancelled"})
                continue

            prediction = engine.predict(race, _context(payload, race))
            documents = {}
            omitted = []
            for name in ("direct", "exhibition", "original_exhibition"):
                path = live_root / f"{name}.json"
                document = _load(path) if path.is_file() else None
                if _pre_deadline(document, race_date, race["deadline"]):
                    documents[name] = document
                elif document is not None:
                    omitted.append(name)
            if "direct" not in documents or "exhibition" not in documents:
                excluded.append({
                    "date": race_date,
                    "race": race_no,
                    "reason": "required_live_data_not_before_deadline",
                    "omitted": omitted,
                })
                continue
            if not apply_live_review(prediction, documents):
                raise RuntimeError(f"live review failed: {race_date} {race_no}R")
            prediction["flyPrediction"] = build_fly_prediction(
                prediction,
                _fly_racers((prediction.get("modelInputs") or {}).get("racers") or []),
            )

            combo = "-".join(map(str, order[:3]))
            regular = [row["combo"] for row in prediction["ai"]]
            fly = [row["combo"] for row in prediction["flyPrediction"]["tickets"]]
            rows.append({
                "date": race_date,
                "race": race_no,
                "result": combo,
                "payout": _payout(result),
                "regularTickets": regular,
                "regularHit": combo in regular,
                "flyTickets": fly,
                "flyHit": combo in fly,
                "isFly": prediction["flyPrediction"]["isFly"],
                "win": prediction["win"],
                "probabilitySums": {
                    key: round(sum(prediction[key].values()), 10)
                    for key in ("win", "second", "third")
                },
                "omittedPostDeadlineDocuments": omitted,
            })

    def metrics(ticket_key, hit_key, predicate=lambda row: True):
        selected = [row for row in rows if predicate(row)]
        hits = sum(bool(row[hit_key]) for row in selected)
        stake = sum(len(row[ticket_key]) * 100 for row in selected)
        returned = sum(row["payout"] for row in selected if row[hit_key])
        return {
            "races": len(selected),
            "hits": hits,
            "hitRatePct": round(hits / len(selected) * 100, 4) if selected else 0.0,
            "stakeYen": stake,
            "returnYen": returned,
            "recoveryRatePct": round(returned / stake * 100, 4) if stake else 0.0,
        }

    return {
        "engine": ENGINE_ID,
        "eligibleRaces": len(rows),
        "regular": metrics("regularTickets", "regularHit"),
        "flyAllRaces": metrics("flyTickets", "flyHit"),
        "flyJudgedRaces": metrics("flyTickets", "flyHit", lambda row: row["isFly"]),
        "rows": rows,
        "excluded": excluded,
        "oddsReadForPrediction": False,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--saved-venue-root", type=Path)
    parser.add_argument("--baseline-engine-dir", type=Path)
    parser.add_argument("--candidate-engine-dir", type=Path)
    parser.add_argument("--single-engine-dir", type=Path)
    args = parser.parse_args()
    if args.single_engine_dir:
        saved_root = args.saved_venue_root.resolve() if args.saved_venue_root else None
        print(json.dumps(run_single(args.single_engine_dir.resolve(), args.source_root.resolve(), saved_root), ensure_ascii=False))
        return 0
    if not args.baseline_engine_dir or not args.candidate_engine_dir:
        parser.error("baseline and candidate engine directories are required")

    reports = {}
    for label, engine_dir in (
        ("old", args.baseline_engine_dir),
        ("new", args.candidate_engine_dir),
    ):
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--source-root", str(args.source_root.resolve()),
            "--single-engine-dir", str(engine_dir.resolve()),
        ]
        if args.saved_venue_root:
            command.extend(["--saved-venue-root", str(args.saved_venue_root.resolve())])
        completed = subprocess.run(command, check=True, capture_output=True, text=True)
        reports[label] = json.loads(completed.stdout)
    reports["sameRaceSet"] = [
        (row["date"], row["race"]) for row in reports["old"]["rows"]
    ] == [
        (row["date"], row["race"]) for row in reports["new"]["rows"]
    ]
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
