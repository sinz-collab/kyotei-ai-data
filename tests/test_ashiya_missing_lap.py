"""Regression for the Ashiya-only reduced LIVE exhibition path."""
import copy
import sys
import unittest
from itertools import permutations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "scripts"),
    str(ROOT / "automation"),
    str(ROOT / "engines/ashiya/ashiya_engine_v1_6"),
]
from fetch_original_exhibition import qualify_ashiya_original
from ashiya_live_v42 import apply_ashiya_live_v42
from ashiya_engine.probability import _exhibition_scores


def racers():
    return [
        dict(lane=i, actual_course=i, national_win_rate=7-i*.3,
             local_win_rate=6, motor_top2_rate=40-i, boat_top2_rate=40,
             exhibition_time=6.7+i*.03, start_timing=.1+i*.01,
             lap_time=None, straight_time=7.0+i*.03, turn_time=5.5+i*.05,
             season_runs=[{"finish": 2, "st": .15}])
        for i in range(1, 7)
    ]


def prediction():
    combos = ["-".join(map(str, x)) for x in list(permutations(range(1, 7), 3))[:10]]
    return {"probabilities": [{"lane": i, "win": (7-i)/21} for i in range(1, 7)],
            "tickets": {"main": combos[:6], "deviation": combos[6:9], "upset": combos[9:]}}


class AshiyaMissingLapTest(unittest.TestCase):
    def test_reduced_snapshot(self):
        raw = {"entries": racers(), "_complete": False, "_published": True}
        raw["entries"][0]["sum"] = "invalid"
        reduced = qualify_ashiya_original(raw)
        self.assertTrue(reduced["_complete"])
        self.assertTrue(reduced["lap_time_missing"])
        self.assertTrue(all(row["lap_time"] is None for row in reduced["entries"]))
        self.assertNotIn("sum", reduced["entries"][0])
        self.assertIn("sum", raw["entries"][0])

    def test_other_missing_metrics_are_not_complete(self):
        for key in ["straight_time", "turn_time"]:
            rows = racers()
            rows[0][key] = None
            self.assertFalse(qualify_ashiya_original({"entries": rows, "_complete": False})["_complete"])

    def test_full_snapshot_unchanged(self):
        rows = racers()
        for row in rows:
            row["lap_time"] = 37.1
        original = {"entries": rows, "_complete": True, "_published": True}
        self.assertEqual(qualify_ashiya_original(original), original)

    def test_live_substitute(self):
        rows = racers()
        race = {"racers": rows, "ashiya_lap_time_missing": True}
        baseline = copy.deepcopy(race)
        out = apply_ashiya_live_v42(prediction(), race)
        audit = out["audit"]["ashiya_live_v42"]
        self.assertEqual(audit["lapMetric"]["status"], "substitute")
        self.assertEqual(audit["normal"]["status"], "applied")
        self.assertEqual(audit["flyTickets"]["status"], "applied")
        self.assertEqual(len(out["flyPrediction"]["tickets"]), 10)
        self.assertEqual(audit["flyProbability"]["status"], "applied")
        self.assertEqual(race, baseline)
        scores = _exhibition_scores(rows, lap_time_missing=True)
        self.assertGreater(scores[0]["win"], scores[-1]["win"])

    def test_missing_exhibition_does_not_substitute(self):
        rows = racers()
        rows[0]["exhibition_time"] = None
        out = apply_ashiya_live_v42(prediction(), {"racers": rows, "ashiya_lap_time_missing": True})
        self.assertNotIn("lapMetric", out["audit"]["ashiya_live_v42"])

if __name__ == "__main__":
    unittest.main()
