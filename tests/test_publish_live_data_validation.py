from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from publish_live_data import (
    generated_publish_paths,
    isolate_invalid_staged_json,
    merge_generated_json,
    rebase_onto_origin_main,
    validate_staged_json,
)


class StagedJsonValidationTest(unittest.TestCase):
    def run_git(self, root: Path, *args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_rejects_conflict_markers_in_staged_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_git(root, "init")
            path = root / "broken.json"
            path.write_text(
                '{\n<<<<<<< Updated upstream\n"value": 1\n=======\n'
                '"value": 2\n>>>>>>> Stashed changes\n}\n',
                encoding="utf-8",
            )
            self.run_git(root, "add", "broken.json")

            errors = validate_staged_json(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("broken.json", errors[0])
            self.assertIn("git_conflict_marker: <<<<<<<", errors[0])

    def test_accepts_valid_staged_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_git(root, "init")
            (root / "valid.json").write_text('{"value": 1}\n', encoding="utf-8")
            self.run_git(root, "add", "valid.json")

            self.assertEqual(validate_staged_json(root), [])

    def test_valid_json_remains_staged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.initialized_repo(root)
            valid = root / "data" / "live" / "2026-09-26" / "wakamatsu" / "04" / "direct.json"
            valid.parent.mkdir(parents=True)
            valid.write_text('{"status": "complete"}\n', encoding="utf-8")
            self.run_git(root, "add", "data")

            self.assertEqual(isolate_invalid_staged_json(root), [])
            staged = subprocess.run(
                ["git", "diff", "--cached", "--name-only"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.splitlines()
            self.assertEqual(staged, [valid.relative_to(root).as_posix()])

    def test_venue_scoped_publish_stages_shared_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            live_root = Path(temporary)
            (live_root / "2026-12-01" / "wakamatsu").mkdir(parents=True)

            paths = generated_publish_paths(live_root, ["wakamatsu"])

            self.assertEqual(paths[0], "data/manifest.json")
            self.assertIn("data/venues/wakamatsu", paths)
            self.assertIn("data/live/2026-12-01/wakamatsu", paths)

    def initialized_repo(self, root: Path) -> None:
        self.run_git(root, "init")
        self.run_git(root, "config", "user.name", "test")
        self.run_git(root, "config", "user.email", "test@example.com")
        (root / ".gitkeep").write_text("", encoding="utf-8")
        self.run_git(root, "add", ".gitkeep")
        self.run_git(root, "commit", "-m", "initial")

    def assert_only_wakamatsu_remains_staged(
        self,
        root: Path,
        fukuoka_content: str,
        expected_reason: str,
    ) -> None:
        self.initialized_repo(root)
        fukuoka_venue = root / "data" / "venues" / "fukuoka" / "20260926.json"
        fukuoka_live = root / "data" / "live" / "2026-09-26" / "fukuoka" / "04" / "direct.json"
        wakamatsu_live = root / "data" / "live" / "2026-09-26" / "wakamatsu" / "04" / "direct.json"
        for path, content in (
            (fukuoka_venue, fukuoka_content),
            (fukuoka_live, '{"status": "complete"}\n'),
            (wakamatsu_live, '{"status": "complete"}\n'),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.run_git(root, "add", "data")

        messages = isolate_invalid_staged_json(root)
        staged = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()

        self.assertEqual(staged, [wakamatsu_live.relative_to(root).as_posix()])
        self.assertEqual(len(messages), 1)
        self.assertIn(expected_reason, messages[0])
        self.assertEqual(fukuoka_venue.read_text(encoding="utf-8"), fukuoka_content)

    def test_conflict_marker_skips_only_broken_venue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            self.assert_only_wakamatsu_remains_staged(
                Path(temporary),
                '{\n<<<<<<< Updated upstream\n"value": 1\n=======\n'
                '"value": 2\n>>>>>>> Stashed changes\n}\n',
                "git_conflict_marker: <<<<<<<",
            )

    def test_parse_error_skips_only_broken_venue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            self.assert_only_wakamatsu_remains_staged(
                Path(temporary),
                '{"value": }\n',
                "json_parse_error:",
            )

    def test_rebase_conflict_is_aborted_without_leaving_markers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remote = root / "remote.git"
            local = root / "local"
            upstream = root / "upstream"
            subprocess.run(
                ["git", "init", "--bare", remote],
                check=True,
                capture_output=True,
                text=True,
            )
            for clone in (local, upstream):
                subprocess.run(
                    ["git", "clone", remote, clone],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.run_git(clone, "config", "user.name", "test")
                self.run_git(clone, "config", "user.email", "test@example.com")

            payload = local / "payload.json"
            payload.write_text('{\n  "value": "base"\n}\n', encoding="utf-8")
            self.run_git(local, "add", "payload.json")
            self.run_git(local, "commit", "-m", "base")
            self.run_git(local, "push", "origin", "HEAD:main")
            self.run_git(upstream, "fetch", "origin", "main")
            self.run_git(upstream, "checkout", "-B", "main", "origin/main")

            payload.write_text('{\n  "value": "local"\n}\n', encoding="utf-8")
            self.run_git(local, "add", "payload.json")
            self.run_git(local, "commit", "-m", "local")

            upstream_payload = upstream / "payload.json"
            upstream_payload.write_text(
                '{\n  "value": "upstream"\n}\n',
                encoding="utf-8",
            )
            self.run_git(upstream, "add", "payload.json")
            self.run_git(upstream, "commit", "-m", "upstream")
            self.run_git(upstream, "push", "origin", "HEAD:main")

            succeeded, message = rebase_onto_origin_main(local)

            self.assertFalse(succeeded)
            self.assertIn("publisher_rebase_conflict_aborted", message)
            self.assertFalse((local / ".git" / "rebase-merge").exists())
            self.assertNotIn("<<<<<<<", payload.read_text(encoding="utf-8"))
            self.assertEqual(
                subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=local,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout,
                "",
            )

    def test_rebase_keeps_newer_timestamp_when_only_manifest_timestamp_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remote = root / "remote.git"
            local = root / "local"
            upstream = root / "upstream"
            subprocess.run(
                ["git", "init", "--bare", remote],
                check=True,
                capture_output=True,
                text=True,
            )
            for clone in (local, upstream):
                subprocess.run(
                    ["git", "clone", remote, clone],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.run_git(clone, "config", "user.name", "test")
                self.run_git(clone, "config", "user.email", "test@example.com")

            manifest = local / "data" / "manifest.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                '{"version": 1, "updatedAt": "2026-12-01T18:48:00+09:00", "venues": []}\n',
                encoding="utf-8",
            )
            self.run_git(local, "add", "data/manifest.json")
            self.run_git(local, "commit", "-m", "base")
            self.run_git(local, "push", "origin", "HEAD:main")
            self.run_git(upstream, "fetch", "origin", "main")
            self.run_git(upstream, "checkout", "-B", "main", "origin/main")

            manifest.write_text(
                '{"version": 1, "updatedAt": "2026-12-01T19:24:00+09:00", "venues": []}\n',
                encoding="utf-8",
            )
            self.run_git(local, "add", "data/manifest.json")
            self.run_git(local, "commit", "-m", "live")

            upstream_manifest = upstream / "data" / "manifest.json"
            upstream_manifest.write_text(
                '{"version": 1, "updatedAt": "2026-12-01T18:54:00+09:00", "venues": []}\n',
                encoding="utf-8",
            )
            self.run_git(upstream, "add", "data/manifest.json")
            self.run_git(upstream, "commit", "-m", "morning")
            self.run_git(upstream, "push", "origin", "HEAD:main")

            succeeded, _message = rebase_onto_origin_main(local)

            self.assertTrue(succeeded)
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8"))["updatedAt"],
                "2026-12-01T19:24:00+09:00",
            )
            self.assertEqual(
                subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=local,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout,
                "",
            )

    def test_three_way_merge_preserves_live_and_official_domains(self) -> None:
        base = {
            "date": "2026-12-11",
            "races": [{
                "race": 1,
                "prediction": {"status": "ready", "revision": 1},
                "racers": [{"lane": 1, "player_id": 1001, "avg_st": ".15"}],
            }],
        }
        upstream = json.loads(json.dumps(base))
        upstream["races"][0]["racers"][0].update({
            "official_course_st_3m": {"average_st": 0.12},
            "boaters_nigashi_rate": 66.7,
        })
        incoming = json.loads(json.dumps(base))
        incoming["races"][0]["prediction"] = {"status": "ready", "revision": 2}
        incoming["races"][0]["predictionHistory"] = [{"revision": 1}, {"revision": 2}]

        merged = merge_generated_json(base, upstream, incoming)
        race = merged["races"][0]

        self.assertEqual(race["prediction"]["revision"], 2)
        self.assertEqual(len(race["predictionHistory"]), 2)
        self.assertEqual(
            race["racers"][0]["official_course_st_3m"]["average_st"],
            0.12,
        )
        self.assertEqual(race["racers"][0]["boaters_nigashi_rate"], 66.7)

    def test_rebase_merges_same_day_manifest_latest_and_dated_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remote = root / "remote.git"
            local = root / "local"
            upstream = root / "upstream"
            subprocess.run(
                ["git", "init", "--bare", remote],
                check=True,
                capture_output=True,
                text=True,
            )
            for clone in (local, upstream):
                subprocess.run(
                    ["git", "clone", remote, clone],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.run_git(clone, "config", "user.name", "test")
                self.run_git(clone, "config", "user.email", "test@example.com")

            base_manifest = {
                "date": "2026-12-11",
                "updatedAt": "2026-12-11T19:53:00+09:00",
                "venues": [{"slug": "wakamatsu", "open": True, "predictionStatus": "ready"}],
            }
            base_venue = {
                "venueId": "wakamatsu",
                "date": "2026-12-11",
                "races": [{
                    "race": 12,
                    "prediction": {"revision": 1},
                    "racers": [{"lane": 1, "player_id": 1001}],
                }],
            }
            manifest = local / "data" / "manifest.json"
            dated = local / "data" / "venues" / "wakamatsu" / "20261211.json"
            latest = dated.with_name("latest.json")
            for path, payload in (
                (manifest, base_manifest),
                (dated, base_venue),
                (latest, base_venue),
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(payload), encoding="utf-8")
            self.run_git(local, "add", "data")
            self.run_git(local, "commit", "-m", "base")
            self.run_git(local, "push", "origin", "HEAD:main")
            self.run_git(upstream, "fetch", "origin", "main")
            self.run_git(upstream, "checkout", "-B", "main", "origin/main")

            live_manifest = json.loads(json.dumps(base_manifest))
            live_manifest["updatedAt"] = "2026-12-11T19:54:13+09:00"
            live_manifest["venues"][0]["lastLiveRace"] = 12
            live_venue = json.loads(json.dumps(base_venue))
            live_venue["races"][0]["prediction"] = {"revision": 2}
            live_venue["races"][0]["predictionHistory"] = [{"revision": 1}, {"revision": 2}]
            for path, payload in ((manifest, live_manifest), (dated, live_venue), (latest, live_venue)):
                path.write_text(json.dumps(payload), encoding="utf-8")
            self.run_git(local, "add", "data")
            self.run_git(local, "commit", "-m", "live")

            official_manifest = json.loads(json.dumps(base_manifest))
            official_manifest["updatedAt"] = "2026-12-11T20:00:04+09:00"
            official_manifest["venues"][0]["officialSupplement"] = "complete"
            official_venue = json.loads(json.dumps(base_venue))
            official_venue["races"][0]["racers"][0]["official_course_st_3m"] = {
                "average_st": 0.12,
            }
            upstream_manifest = upstream / "data" / "manifest.json"
            upstream_dated = upstream / "data" / "venues" / "wakamatsu" / "20261211.json"
            upstream_latest = upstream_dated.with_name("latest.json")
            for path, payload in (
                (upstream_manifest, official_manifest),
                (upstream_dated, official_venue),
                (upstream_latest, official_venue),
            ):
                path.write_text(json.dumps(payload), encoding="utf-8")
            self.run_git(upstream, "add", "data")
            self.run_git(upstream, "commit", "-m", "official")
            self.run_git(upstream, "push", "origin", "HEAD:main")

            succeeded, message = rebase_onto_origin_main(local)

            self.assertTrue(succeeded, message)
            merged_manifest = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(merged_manifest["updatedAt"], "2026-12-11T20:00:04+09:00")
            self.assertEqual(merged_manifest["venues"][0]["lastLiveRace"], 12)
            self.assertEqual(merged_manifest["venues"][0]["officialSupplement"], "complete")
            for path in (dated, latest):
                race = json.loads(path.read_text(encoding="utf-8"))["races"][0]
                self.assertEqual(race["prediction"]["revision"], 2)
                self.assertEqual(len(race["predictionHistory"]), 2)
                self.assertEqual(
                    race["racers"][0]["official_course_st_3m"]["average_st"],
                    0.12,
                )


if __name__ == "__main__":
    unittest.main()
