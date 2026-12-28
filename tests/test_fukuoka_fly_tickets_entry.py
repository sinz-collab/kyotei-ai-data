from __future__ import annotations

import copy
import itertools
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engines" / "fukuoka_v1"))
from fukuoka_fly_tickets_entry import tickets_with_actual_entry
from fukuoka_fly_tickets_v14 import tickets_v14


def race_for(entry):
    return {
        "racers": [
            {"lane": i, "actual_course": i, "class": "A2", "avg_st": .15,
             "nat_win": 5 + i / 4, "motor_2": 30 + i,
             "boaters_sashi_rate": 4 + i, "boaters_makuri_rate": i}
            for i in range(1, 7)
        ],
        "prediction": {"win": {str(i): 20 - i for i in range(1, 7)}},
        "live": {
            "direct": {"actual_entry": list(entry), "entry_changed": list(entry) != list(range(1, 7))},
            "exhibition": {"entries": [
                {"lane": i, "start_time": .08 + i / 100, "exhibition_time": 6.75 + i / 100}
                for i in range(1, 7)
            ]},
        },
    }


class TestFukuokaFlyTicketsActualEntry(unittest.TestCase):
    def test_standard_entry_identical(self):
        race = race_for(range(1, 7))
        self.assertEqual(tickets_with_actual_entry(race), tickets_v14(race))

    def test_all_complete_entry_permutations(self):
        for entry in itertools.permutations(range(1, 7)):
            race = race_for(entry)
            before = copy.deepcopy(race)
            actual = tickets_with_actual_entry(race)
            self.assertEqual(race, before)
            self.assertEqual(tickets_with_actual_entry(race), actual)
            self.assertEqual(len(actual["tickets"]), 10)
            self.assertEqual(len(set(actual["tickets"])), 10)
            self.assertEqual([len(actual[key]) for key in ("Main6", "Zure2", "Ana2")], [6, 2, 2])
            for combo in actual["tickets"]:
                lanes = combo.split("-")
                self.assertEqual(len(set(lanes)), 3)
                self.assertNotEqual(lanes[0], "1")
            self.assertFalse(actual["oddsUsed"])
            self.assertFalse(actual["resultsUsed"])
            if entry != tuple(range(1, 7)):
                self.assertEqual(actual["actualEntry"], list(entry))
                self.assertEqual(actual["entryAdjustment"], "actual_course_v1")

    def test_invalid_or_incomplete_entry(self):
        for entry in ([1, 2, 3, 4, 5, 5], [1, 2, 3, 4, 5], []):
            race = race_for(entry)
            with self.assertRaisesRegex(ValueError, "invalid_actual_entry"):
                tickets_with_actual_entry(race)
        race = race_for([1, 2, 3, 4, 6, 5])
        race["live"]["exhibition"]["entries"].pop()
        with self.assertRaisesRegex(ValueError, "live_inputs_incomplete"):
            tickets_with_actual_entry(race)

    def test_changed_entry_affects_course_sensitive_scoring(self):
        race = race_for([1, 2, 3, 4, 6, 5])
        # Make the actual fifth-course boat the unambiguous main head.
        race["prediction"]["win"] = {str(i): 1 for i in range(1, 7)}
        race["prediction"]["win"]["6"] = 95
        for row in race["racers"]:
            row.update(nat_win=5, motor_2=30, avg_st=.15,
                       boaters_sashi_rate=0, boaters_makuri_rate=0, **{"class": "A2"})
        result = tickets_with_actual_entry(race)
        self.assertEqual(result["mainHead"], 6)
        # Boat 5 is now immediately outside boat 6 (course 6 vs course 5).
        self.assertEqual(result["Main6"][0].split("-"), ["6", "1", "5"])


if __name__ == "__main__":
    unittest.main()
