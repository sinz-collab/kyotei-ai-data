from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
import unittest

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "automation"))
from fetch_one import next_day_tide_from_tables
from run_wakamatsu_fly_v1_shadow import AdapterFallback, _tide_input


class WakamatsuOvernightTideTest(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "date": "2026-12-21",
            "tide": {
                "date": "2026-12-21",
                "events": [
                    {"type": "干潮", "time": "01:30", "level": 18},
                    {"type": "満潮", "time": "07:59", "level": 94},
                    {"type": "干潮", "time": "13:00", "level": 50},
                    {"type": "満潮", "time": "19:30", "level": 125},
                ],
            },
        }
        table = pd.DataFrame([
            ["12月22日(火)", "08:59 20:20", "101cm 136cm", "02:30 14:00", "6cm 47cm", "大潮"]
        ])
        self.next_day = next_day_tide_from_tables([table], "2026-12-21")

    def test_same_day_and_next_day_brackets(self):
        before = _tide_input(self.payload, {"deadline": "19:03"})
        with self.assertRaisesRegex(AdapterFallback, "tide_bracket_unavailable"):
            _tide_input(self.payload, {"deadline": "19:30"})
        self.payload["tide"]["nextDay"] = self.next_day
        self.assertEqual(_tide_input(self.payload, {"deadline": "19:03"}), before)
        for deadline in ("19:30", "19:56", "20:25", "21:00", "21:27", "21:53", "22:22", "22:50"):
            with self.subTest(deadline=deadline):
                data = _tide_input(self.payload, {"deadline": deadline})
                self.assertEqual(data["直後潮汐時刻"], "02:30")
                self.assertEqual(data["直後潮位cm"], 6)
                self.assertEqual(data["上げ下げ"], "下げ潮")

    def test_stale_date_is_rejected(self):
        self.payload["tide"]["nextDay"] = deepcopy(self.next_day)
        self.payload["tide"]["nextDay"]["date"] = "2026-12-23"
        with self.assertRaisesRegex(AdapterFallback, "tide_bracket_unavailable"):
            _tide_input(self.payload, {"deadline": "19:30"})

    def test_year_boundary(self):
        table = pd.DataFrame([["1月1日(金)", "07:00", "100cm", "01:00", "10cm", "中潮"]])
        result = next_day_tide_from_tables([table], "2026-12-31")
        self.assertEqual(result["date"], "2027-01-01")
        self.assertEqual(result["events"][0]["time"], "01:00")


if __name__ == "__main__":
    unittest.main()
