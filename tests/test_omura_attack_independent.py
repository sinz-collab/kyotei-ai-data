from __future__ import annotations

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
ATTACK_ROOT = ROOT / "engines" / "omura" / "omura_attack_v1"
AUTOMATION = ROOT / "automation"
for directory in (ATTACK_ROOT, AUTOMATION):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from omura_attack import evaluate_omura_attack  # noqa: E402
import apply_omura_v1 as apply_omura  # noqa: E402


def racer(lane: int) -> dict:
    return {
        "lane": lane,
        "name": f"boat-{lane}",
        "class": "A2" if lane in (1, 3) else "B1",
        "nat_win": 6.2 - lane * 0.15,
        "avg_st": 0.14 + lane * 0.005,
        "motor_2": 30 + lane,
        "motor_3": 45 + lane,
        "boaters_escape_rate": 58 if lane == 1 else None,
        "boaters_sashi_rate": 24 if lane == 2 else None,
        "boaters_makuri_rate": 12 + lane * 2,
        "boaters_makuri_sashi_rate": 9 + lane,
        "season_runs": [
            {"st": ".12", "finish": "2着"},
            {"st": ".16", "finish": "3着"},
        ],
        "recent_course_6m_by_course": {
            str(course): {
                "starts": 12,
                "aptitude_score": 50 + lane,
                "win_rate": 0.1,
                "top3_rate": 0.5,
                "average_st": 0.15,
                "kimarite": {"逃げ": 3, "差し": 1, "まくり": 1, "まくり差し": 1},
            }
            for course in range(1, 7)
        },
    }


def payload(day: int = 3) -> tuple[dict, dict]:
    race = {
        "race": 1,
        "eventDay": day,
        "racers": [racer(lane) for lane in range(1, 7)],
    }
    return {"venueId": "omura", "venue": "大村", "date": "2026-12-07", "races": [race]}, race


class TestIndependentOmuraAttack(unittest.TestCase):
    def test_all_fifteen_pairs_follow_actual_entry_and_all_inner_boats(self) -> None:
        data, race = payload()
        race["weather"] = {"actual_entry": [1, 3, 2, 4, 6, 5]}
        result = evaluate_omura_attack(data, race)
        self.assertEqual(result["entryOrder"], [1, 3, 2, 4, 6, 5])
        self.assertEqual(result["pairComparisonCount"], 15)
        self.assertEqual(len(result["pairComparisons"]), 15)
        by_lane = {row["lane"]: row for row in result["boats"]}
        for lane in (2, 3, 4, 5, 6):
            course = by_lane[lane]["entryCourse"]
            self.assertEqual(len(by_lane[lane]["innerBoatsEvaluated"]), course - 1)

    def test_probability_contract_and_missing_values_are_neutral(self) -> None:
        data, race = payload()
        for row in race["racers"]:
            for key in ("nat_win", "avg_st", "motor_2", "motor_3"):
                row.pop(key, None)
            row.pop("recent_course_6m_by_course", None)
        result = evaluate_omura_attack(data, race)
        self.assertGreater(len(result["dataQuality"]["missingFields"]), 0)
        self.assertGreaterEqual(result["headFlyProbability"], 0)
        self.assertLessEqual(result["headFlyProbability"], 100)
        self.assertGreaterEqual(result["completeFlyProbability"], 0)
        self.assertLessEqual(result["completeFlyProbability"], result["headFlyProbability"])

    def test_day_one_ignores_meeting_st_and_later_days_shrink_by_runs(self) -> None:
        data, race = payload(day=1)
        day1 = evaluate_omura_attack(data, race)
        fusion = day1["boats"][0]["stFusion"]
        self.assertTrue(fusion["dayOneUsesNormalSt"])
        self.assertEqual(fusion["meetingWeight"], 0.0)
        data3, race3 = payload(day=3)
        day3 = evaluate_omura_attack(data3, race3)
        fusion3 = day3["boats"][0]["stFusion"]
        self.assertAlmostEqual(fusion3["meetingWeight"], 2 / 6, places=4)

    def test_live_correction_is_explicitly_unverified(self) -> None:
        data, race = payload()
        race["live"] = {
            "direct": {"actual_entry": [1, 2, 3, 4, 5, 6], "wind_speed": 6, "wave_height": 5},
            "exhibition": {"entries": [
                {"lane": lane, "start_time": 0.10 + lane / 100, "exhibition_time": 6.70 + lane / 100}
                for lane in range(1, 7)
            ]},
            "original_exhibition": {"entries": [
                {"lane": lane, "straight_time": 7.50 + lane / 100, "turn_time": 6.20 + lane / 100, "lap_time": 37 + lane / 10}
                for lane in range(1, 7)
            ]},
        }
        result = evaluate_omura_attack(data, race, stage="final")
        correction = result["lastMinuteCorrection"]
        self.assertEqual(correction["coefficientStatus"], "unverified_research_candidate")
        self.assertFalse(correction["confirmedCoefficientUsed"])
        self.assertEqual(result["estimateStatus"], "provisional_unverified_coefficients")

    def test_other_venue_rejected(self) -> None:
        data, race = payload()
        data["venueId"] = "toda"
        data["venue"] = "戸田"
        with self.assertRaisesRegex(ValueError, "omura_only"):
            evaluate_omura_attack(data, race)

    def test_incomplete_attack_attachment_falls_back_to_existing_engine_fields(self) -> None:
        engine_result = {
            "probabilities": {"boats": [
                {"lane": lane, "win_percent": 100 / 6, "second_percent": 100 / 6,
                 "third_percent": 100 / 6, "top3_percent": 50}
                for lane in range(1, 7)
            ]},
            "tickets": {
                "main": [{"ticket": f"1-2-{lane}", "probability": .1} for lane in range(1, 7)],
                "deviation": [{"ticket": "2-1-3", "probability": .05}, {"ticket": "3-1-2", "probability": .05}],
                "upset": [{"ticket": "4-1-2", "probability": .03}, {"ticket": "5-1-2", "probability": .03}],
            },
            "sab": {"rank": "A", "score": 70},
            "scenario": {"primary": "nige", "probabilities": {"nige": .5}},
            "data_quality": {"completeness": .8, "missing_fields": []},
        }
        before = apply_omura.site_prediction(deepcopy(engine_result))
        attached = apply_omura.site_prediction(deepcopy(engine_result), {"headFlyProbability": 31.2})
        preserved = ("win", "second", "third", "top3", "sab", "ai", "aiUpset", "tickets")
        for key in preserved:
            self.assertEqual(attached[key], before[key])
        self.assertEqual(attached["omuraProbabilityFusion"]["status"], "fallback_legacy")

    def test_attack_only_backfill_preserves_every_existing_field(self) -> None:
        data, first_race = payload()
        data["races"] = []
        data["preds"] = {}
        for race_no in range(1, 13):
            row = deepcopy(first_race)
            row["race"] = race_no
            row["prediction"] = {
                "win": {str(lane): lane for lane in range(1, 7)},
                "sab": "A",
                "ai": [{"combo": "1-2-3"}],
            }
            data["races"].append(row)
            data["preds"][str(race_no)] = deepcopy(row["prediction"])
        before = deepcopy(data)
        updated = apply_omura.apply_omura_attack_only(data, "2026-12-07")
        self.assertEqual(data, before)
        self.assertEqual(apply_omura._without_omura_attack(updated), before)
        self.assertTrue(all(
            race["prediction"]["omuraAttack"]["stage"] == "morning"
            for race in updated["races"]
        ))

    def test_saved_json_is_not_mutated(self) -> None:
        path = ROOT / "data" / "venues" / "omura" / "20261206.json"
        if not path.is_file():
            self.skipTest("saved Omura fixture unavailable")
        before_bytes = path.read_bytes()
        data = json.loads(before_bytes)
        evaluate_omura_attack(data, data["races"][0], stage="final")
        self.assertEqual(path.read_bytes(), before_bytes)


if __name__ == "__main__":
    unittest.main()
