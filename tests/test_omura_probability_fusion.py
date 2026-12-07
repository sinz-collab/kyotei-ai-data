from __future__ import annotations

import csv
import itertools
import json
import sys
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
AUTOMATION = ROOT / "automation"
if str(AUTOMATION) not in sys.path:
    sys.path.insert(0, str(AUTOMATION))

from omura_probability_fusion import MODEL_VERSION, fuse_omura_prediction  # noqa: E402
import apply_omura_v1 as apply_omura  # noqa: E402


FIXTURE = ROOT / "validation" / "omura_attack_v1_20261204_06"


def base_tickets(prediction: dict, fly: bool = False) -> list[str]:
    rows = []
    for order in itertools.permutations(range(1, 7), 3):
        if fly and order[0] == 1:
            continue
        score = (
            float(prediction["win"][str(order[0])])
            * float(prediction["second"][str(order[1])])
            * float(prediction["third"][str(order[2])])
        )
        rows.append((score, "-".join(map(str, order))))
    rows.sort(key=lambda item: (-item[0], item[1]))
    return [combo for _, combo in rows[:10]]


class TestOmuraProbabilityFusion(unittest.TestCase):
    def sample_prediction(self) -> dict:
        return {
            "win": {str(lane): value for lane, value in enumerate((42, 23, 14, 9, 7, 5), 1)},
            "second": {str(lane): value for lane, value in enumerate((20, 25, 19, 15, 12, 9), 1)},
            "third": {str(lane): value for lane, value in enumerate((12, 20, 21, 18, 16, 13), 1)},
            "top3": {},
            "sab": "A",
            "ai": [{"combo": "1-2-3"}],
            "aiUpset": [{"combo": "2-1-3"}],
            "tickets": [{"combo": "1-2-3"}, {"combo": "2-1-3"}],
        }

    @staticmethod
    def attack(head: float = 35.0, complete: float = 10.0) -> dict:
        return {
            "status": "complete",
            "headFlyProbability": head,
            "completeFlyProbability": complete,
        }

    def test_probability_and_ticket_contracts(self) -> None:
        fused = fuse_omura_prediction(self.sample_prediction(), self.attack())
        self.assertEqual(fused["omuraProbabilityFusion"]["status"], "applied")
        self.assertEqual(fused["omuraProbabilityFusion"]["fusionRate"], 0.2)
        ordered = fused["trifectaProbabilities"]["ordered"]
        self.assertEqual(len(ordered), 120)
        self.assertAlmostEqual(sum(row["probability"] for row in ordered), 100.0, places=9)
        for key in ("win", "second", "third"):
            self.assertEqual(len(fused[key]), 6)
            self.assertAlmostEqual(sum(fused[key].values()), 100.0, places=6)
        self.assertEqual(len(fused["tickets"]), 10)
        self.assertEqual(len(fused["flyPrediction"]["tickets"]), 10)
        self.assertTrue(all(not row["combo"].startswith("1-") for row in fused["flyPrediction"]["tickets"]))
        self.assertFalse(fused["omuraProbabilityFusion"]["oddsUsed"])

    def test_missing_or_invalid_attack_falls_back_and_double_fusion_is_blocked(self) -> None:
        legacy = self.sample_prediction()
        missing = fuse_omura_prediction(legacy, None)
        for key in ("win", "second", "third", "top3", "sab", "ai", "aiUpset", "tickets"):
            self.assertEqual(missing[key], legacy[key])
        self.assertEqual(missing["omuraProbabilityFusion"]["status"], "fallback_legacy")
        invalid = fuse_omura_prediction(legacy, self.attack(10, 20))
        self.assertEqual(invalid["omuraProbabilityFusion"]["status"], "fallback_legacy")
        once = fuse_omura_prediction(legacy, self.attack())
        self.assertEqual(fuse_omura_prediction(once, self.attack()), once)

    def test_required_20261204_06_reproduction(self) -> None:
        with (FIXTURE / "race_comparison.csv").open(encoding="utf-8-sig") as stream:
            comparisons = list(csv.DictReader(stream))
        with (FIXTURE / "official_payouts.csv").open(encoding="utf-8") as stream:
            payouts = {
                (row["date"], int(row["race"])): int(row["payout"])
                for row in csv.DictReader(stream)
            }
        expected_daily = {
            "2026-12-04": (6, 6, 1, 2),
            "2026-12-05": (6, 7, 1, 2),
            "2026-12-06": (5, 7, 4, 4),
        }
        totals = {"oldNormal": 0, "newNormal": 0, "oldFly": 0, "newFly": 0,
                  "oldNormalPayout": 0, "newNormalPayout": 0,
                  "oldFlyPayout": 0, "newFlyPayout": 0}

        for date, expected in expected_daily.items():
            source = ROOT / "data" / "venues" / "omura" / f"{date.replace('-', '')}.json"
            before = source.read_bytes()
            payload = json.loads(before)
            daily = [0, 0, 0, 0]
            for row in (item for item in comparisons if item["date"] == date):
                race_no = int(row["race"])
                result = row["result"]
                prediction = deepcopy(payload["races"][race_no - 1]["predictionFinal"])
                old_normal = base_tickets(prediction)
                old_fly = base_tickets(prediction, fly=True)
                attack = self.attack(
                    float(row["new_final_head_fly"]),
                    float(row["new_final_complete_fly"]),
                )
                fused = fuse_omura_prediction(prediction, attack)
                new_normal = [item["combo"] for item in fused["tickets"]]
                new_fly = [item["combo"] for item in fused["flyPrediction"]["tickets"]]
                ticket_sets = (old_normal, new_normal, old_fly, new_fly)
                payout = payouts[(date, race_no)]
                total_keys = ("oldNormal", "newNormal", "oldFly", "newFly")
                payout_keys = ("oldNormalPayout", "newNormalPayout", "oldFlyPayout", "newFlyPayout")
                for index, tickets in enumerate(ticket_sets):
                    if result in tickets:
                        daily[index] += 1
                        totals[total_keys[index]] += 1
                        totals[payout_keys[index]] += payout
            self.assertEqual(tuple(daily), expected)
            self.assertEqual(source.read_bytes(), before)

        self.assertEqual(totals["oldNormal"], 17)
        self.assertEqual(totals["newNormal"], 20)
        self.assertEqual(totals["oldFly"], 6)
        self.assertEqual(totals["newFly"], 8)
        self.assertEqual(totals["oldNormalPayout"], 30510)
        self.assertEqual(totals["newNormalPayout"], 39530)
        self.assertEqual(totals["oldFlyPayout"], 20950)
        self.assertEqual(totals["newFlyPayout"], 36390)
        self.assertAlmostEqual((30510 + 20950) / 72000 * 100, 71.47, places=2)
        self.assertAlmostEqual((39530 + 36390) / 72000 * 100, 105.44, places=2)

    def test_saved_cutover_updates_only_races_before_deadline(self) -> None:
        source = ROOT / "data" / "venues" / "omura" / "20261207.json"
        payload = json.loads(source.read_bytes())
        fused, updated = apply_omura.apply_fusion_to_open_races(
            payload,
            "2026-12-07",
            now=datetime(2026, 12, 7, 16, 30, tzinfo=ZoneInfo("Asia/Tokyo")),
        )
        self.assertEqual(updated, list(range(4, 13)))
        for race_no in range(1, 4):
            self.assertEqual(fused["races"][race_no - 1], payload["races"][race_no - 1])
        for race_no in range(4, 13):
            prediction = fused["races"][race_no - 1]["prediction"]
            self.assertEqual(prediction["omuraProbabilityFusion"]["status"], "applied")
            self.assertEqual(len(prediction["tickets"]), 10)
            self.assertEqual(len(prediction["flyPrediction"]["tickets"]), 10)


if __name__ == "__main__":
    unittest.main()
