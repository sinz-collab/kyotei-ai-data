from __future__ import annotations

import sys
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from monitor_live_publication import publication_stale


class LivePublicationWatchdogTest(unittest.TestCase):
    def test_recovers_pending_publication_after_five_minutes(self) -> None:
        self.assertTrue(publication_stale(
            now=1_000,
            newest_source=950,
            remote_publication=699,
            has_pending_data=True,
            threshold_seconds=300,
        ))

    def test_does_not_republish_without_pending_data(self) -> None:
        self.assertFalse(publication_stale(
            now=1_000,
            newest_source=600,
            remote_publication=650,
            has_pending_data=False,
            threshold_seconds=300,
        ))

    def test_waits_until_threshold(self) -> None:
        self.assertFalse(publication_stale(
            now=1_000,
            newest_source=950,
            remote_publication=800,
            has_pending_data=True,
            threshold_seconds=300,
        ))


if __name__ == "__main__":
    unittest.main()
