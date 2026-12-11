from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path

from live_common import ROOT, load_config, process_lock, resolve_root

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engines.tokoname_v1.tokoname_site_pipeline import (
    is_valid_preliminary_prediction,
    validate_site_prediction,
)
from engines.tokoname_v1.fly_tickets_v4 import validate_prediction as validate_fly_tickets_v4


TOKONAME = "tokoname"
GIT_CONFLICT_MARKERS = ("<<<<<<<", "=======", ">>>>>>>")
TOKONAME_LANE1_FLY_KEYS = (
    "lane1FlyProbability",
    "lane1FlyLevel",
    "lane1FlyStage",
    "lane1FlyDetail",
)
MISSING = object()
UPSTREAM_OWNED_KEYS = {
    "official_course_st_3m",
    "officialFieldStatus",
    "officialSupplementSource",
    "supplement_sources",
    "motor_recent",
    "recent_course_6m",
    "recent_course_6m_by_course",
    "season_groups",
    "season_runs",
}
KEYED_LIST_FIELDS = {
    "venues": ("slug",),
    "races": ("race",),
    "racers": ("lane",),
    "deadlines": ("race",),
    "entries": ("lane",),
}


def venue_slug(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
        raise argparse.ArgumentTypeError(f"invalid venue slug: {value}")
    return value


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)


def repository_is_clean(repo_root: Path) -> bool:
    status = run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        repo_root,
    )
    if status.returncode:
        raise RuntimeError(f"git_status_failed: {status.stderr.strip()}")
    return not status.stdout.strip()


def _item_identity(item: object, keys: tuple[str, ...]) -> tuple | None:
    if not isinstance(item, dict):
        return None
    values = tuple(item.get(key) for key in keys)
    return values if all(value is not None for value in values) else None


def _merge_keyed_list(
    base: list,
    upstream: list,
    incoming: list,
    field: str,
    path: tuple[str, ...],
) -> list:
    keys = KEYED_LIST_FIELDS[field]
    indexes = []
    order = []
    for values in (base, upstream, incoming):
        index = {}
        for item in values:
            identity = _item_identity(item, keys)
            if identity is None:
                return deepcopy(incoming)
            index[identity] = item
            if identity not in order:
                order.append(identity)
        indexes.append(index)
    base_index, upstream_index, incoming_index = indexes
    return [
        _merge_json_value(
            base_index.get(identity, MISSING),
            upstream_index.get(identity, MISSING),
            incoming_index.get(identity, MISSING),
            field,
            (*path, "/".join(str(value) for value in identity)),
        )
        for identity in order
        if identity in upstream_index or identity in incoming_index
    ]


def _merge_json_value(
    base: object,
    upstream: object,
    incoming: object,
    field: str,
    path: tuple[str, ...],
) -> object:
    """Loss-resistant three-way merge for generated publication JSON.

    ``upstream`` is origin/main (morning/official supplements) and
    ``incoming`` is the LIVE commit being replayed. Missing objects are kept
    when the other publisher still has them; generated publication conflicts
    must never delete predictions, history, or supplement domains.
    """
    if upstream is MISSING:
        return deepcopy(incoming)
    if incoming is MISSING:
        return deepcopy(upstream)
    if upstream == incoming:
        return deepcopy(upstream)
    if base is not MISSING:
        if incoming == base:
            return deepcopy(upstream)
        if upstream == base:
            return deepcopy(incoming)

    if isinstance(upstream, dict) and isinstance(incoming, dict):
        base_dict = base if isinstance(base, dict) else {}
        merged = {}
        for key in dict.fromkeys((*upstream.keys(), *incoming.keys())):
            merged[key] = _merge_json_value(
                base_dict.get(key, MISSING),
                upstream.get(key, MISSING),
                incoming.get(key, MISSING),
                key,
                (*path, key),
            )
        return merged

    if isinstance(upstream, list) and isinstance(incoming, list):
        base_list = base if isinstance(base, list) else []
        if field in KEYED_LIST_FIELDS:
            return _merge_keyed_list(base_list, upstream, incoming, field, path)
        if "history" in field.lower():
            merged = deepcopy(upstream)
            for item in incoming:
                if item not in merged:
                    merged.append(deepcopy(item))
            return merged
        if field in UPSTREAM_OWNED_KEYS or field.startswith("boaters_"):
            return deepcopy(upstream)
        return deepcopy(incoming)

    if field in {"updatedAt", "updated_at", "fetched_at"}:
        if isinstance(upstream, str) and isinstance(incoming, str):
            return max(upstream, incoming)
    if field in UPSTREAM_OWNED_KEYS or field.startswith("boaters_"):
        return deepcopy(upstream)
    return deepcopy(incoming)


def merge_generated_json(base: dict, upstream: dict, incoming: dict) -> dict:
    merged = _merge_json_value(base, upstream, incoming, "", ())
    if not isinstance(merged, dict):
        raise ValueError("publisher_merged_object_required")
    return merged


def resolve_generated_json_rebase(repo_root: Path) -> tuple[bool, str]:
    """Continue a rebase across generated manifest and venue conflicts.

    Morning publication and LIVE publication both advance the shared manifest
    and venue files. Three-way merge their independent domains so same-day
    official supplements cannot remove LIVE predictions/history and LIVE
    updates cannot roll back newly validated supplements.
    """
    while True:
        conflicts = run(
            ["git", "diff", "--name-only", "--diff-filter=U"],
            repo_root,
        )
        if conflicts.returncode:
            return False, conflicts.stderr.strip() or "publisher_conflict_list_failed"
        conflict_paths = conflicts.stdout.splitlines()
        for conflict_path in conflict_paths:
            if conflict_path != "data/manifest.json" and not re.fullmatch(
                r"data/venues/[a-z0-9_-]+/(?:latest|[0-9]{8})\.json",
                conflict_path,
            ):
                return False, f"publisher_rebase_conflict_unsafe: {conflict_path}"

            versions: list[dict] = []
            for stage_no in (1, 2, 3):
                shown = run(["git", "show", f":{stage_no}:{conflict_path}"], repo_root)
                if shown.returncode:
                    if stage_no == 1:
                        versions.append({})
                        continue
                    return False, shown.stderr.strip() or "publisher_stage_read_failed"
                try:
                    payload = json.loads(shown.stdout)
                except json.JSONDecodeError as exc:
                    return False, f"publisher_stage_invalid: {exc}"
                if not isinstance(payload, dict):
                    return False, "publisher_stage_object_required"
                versions.append(payload)

            base, upstream, incoming = versions
            dates = [value.get("date") for value in (upstream, incoming)]
            if all(isinstance(value, str) for value in dates) and dates[0] != dates[1]:
                merged = deepcopy(max((upstream, incoming), key=lambda item: item["date"]))
            else:
                try:
                    merged = merge_generated_json(base, upstream, incoming)
                except (TypeError, ValueError) as exc:
                    return False, f"publisher_generated_merge_failed: {exc}"

            atomic_write_json(repo_root / conflict_path, merged)
            added = run(["git", "add", conflict_path], repo_root)
            if added.returncode:
                return False, added.stderr.strip() or "publisher_conflict_add_failed"
        continued = run(
            ["git", "-c", "core.editor=true", "rebase", "--continue"],
            repo_root,
        )
        if continued.returncode == 0:
            return True, continued.stdout.strip()


def rebase_onto_origin_main(repo_root: Path) -> tuple[bool, str]:
    """Rebase a clean, committed publisher state and abort on any conflict."""
    if not repository_is_clean(repo_root):
        return False, "publisher_worktree_not_clean_before_rebase"

    fetched = run(["git", "fetch", "origin", "main"], repo_root)
    if fetched.returncode:
        return False, fetched.stderr.strip() or "publisher_fetch_failed"

    rebased = run(["git", "rebase", "origin/main"], repo_root)
    if rebased.returncode == 0:
        return True, rebased.stdout.strip()

    conflict_message = (rebased.stdout + rebased.stderr).strip()
    resolved, resolved_message = resolve_generated_json_rebase(repo_root)
    if resolved:
        return True, resolved_message
    aborted = run(["git", "rebase", "--abort"], repo_root)
    if aborted.returncode:
        return False, (
            "publisher_rebase_conflict_and_abort_failed: "
            f"{conflict_message}; {aborted.stderr.strip()}"
        )
    return False, (
        "publisher_rebase_conflict_aborted: "
        f"{conflict_message}; {resolved_message}"
    )


def copy_changed_live_files(
    source_root: Path,
    repo_root: Path,
    venue: str | None = None,
) -> int:
    destination_root = repo_root / "data" / "live"
    copied = 0
    for source in source_root.rglob("*"):
        if not source.is_file() or source.is_symlink():
            continue
        relative = source.relative_to(source_root)
        if venue is not None and (len(relative.parts) < 2 or relative.parts[1] != venue):
            continue
        destination = destination_root / relative
        if destination.exists() and source.read_bytes() == destination.read_bytes():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied += 1
    return copied


def generated_publish_paths(live_root: Path, selected_venues: list[str]) -> list[str]:
    if not selected_venues:
        return ["data/live", "data/venues", "data/manifest.json"]

    # Venue apply scripts also advance the shared manifest timestamp. Leaving
    # it unstaged makes the worktree dirty after the venue-scoped commit.
    paths = ["data/manifest.json"]
    for venue in selected_venues:
        paths.append(f"data/venues/{venue}")
        paths.extend(
            f"data/live/{date_dir.name}/{venue}"
            for date_dir in live_root.iterdir()
            if date_dir.is_dir() and (date_dir / venue).is_dir()
        )
    return paths


def load_json(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"json_object_required: {path}")
    return payload


def atomic_write_json(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def staged_paths(repo_root: Path) -> list[str]:
    staged = run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        repo_root,
    )
    if staged.returncode:
        raise RuntimeError(f"staged_file_list_failed: {staged.stderr.strip()}")
    return staged.stdout.splitlines()


def invalid_staged_json(repo_root: Path) -> list[tuple[str, str]]:
    errors = []
    for relative in staged_paths(repo_root):
        if not relative.lower().endswith(".json"):
            continue
        path = repo_root / relative
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append((relative, f"read_error: {exc}"))
            continue

        marker = next((value for value in GIT_CONFLICT_MARKERS if value in text), None)
        if marker is not None:
            errors.append((relative, f"git_conflict_marker: {marker}"))
            continue
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            errors.append((relative, f"json_parse_error: {exc}"))
    return errors


def venue_from_publish_path(relative: str) -> str | None:
    parts = Path(relative).parts
    if len(parts) >= 3 and parts[:2] == ("data", "venues"):
        return parts[2]
    if len(parts) >= 4 and parts[:2] == ("data", "live"):
        return parts[3]
    return None


def isolate_invalid_staged_json(repo_root: Path) -> list[str]:
    invalid = invalid_staged_json(repo_root)
    if not invalid:
        return []

    invalid_paths = {relative for relative, _reason in invalid}
    invalid_venues = {
        venue
        for relative, _reason in invalid
        if (venue := venue_from_publish_path(relative)) is not None
    }
    excluded = [
        relative
        for relative in staged_paths(repo_root)
        if relative in invalid_paths
        or venue_from_publish_path(relative) in invalid_venues
    ]
    if excluded:
        restored = run(["git", "restore", "--staged", "--", *excluded], repo_root)
        if restored.returncode:
            raise RuntimeError(f"invalid_json_unstage_failed: {restored.stderr.strip()}")

    messages = []
    for relative, reason in invalid:
        message = f"Skipping invalid JSON: {relative}: {reason}"
        print(message, file=sys.stderr)
        messages.append(message)
    for venue in sorted(invalid_venues):
        print(f"Skipping venue for this publish run: {venue}", file=sys.stderr)
    return messages


def validate_staged_json(repo_root: Path) -> list[str]:
    try:
        invalid = invalid_staged_json(repo_root)
    except RuntimeError as exc:
        return [str(exc)]

    return [f"{relative}: {reason}" for relative, reason in invalid]


def race_index(document: dict) -> dict[int, dict]:
    return {
        int(race.get("race") or 0): race
        for race in document.get("races") or []
        if int(race.get("race") or 0) in range(1, 13)
    }


def without_prediction_fields(document: dict) -> dict:
    comparable = deepcopy(document)
    for key in (
        "engine",
        "engineVersion",
        "predictionStatus",
        "predictionReason",
    ):
        comparable.pop(key, None)
    for race in comparable.get("races") or []:
        race.pop("prediction", None)
        race.pop("predictionPre", None)
    return comparable


def tokoname_lane1_fly_is_complete(prediction: dict) -> bool:
    if any(key not in prediction for key in TOKONAME_LANE1_FLY_KEYS):
        return False
    probability = prediction["lane1FlyProbability"]
    detail = prediction["lane1FlyDetail"]
    return (
        isinstance(probability, (int, float))
        and 0.0 <= probability <= 100.0
        and isinstance(prediction["lane1FlyLevel"], str)
        and prediction["lane1FlyStage"] in {"morning", "post_exhibition"}
        and isinstance(detail, dict)
        and detail.get("probability") == probability
        and detail.get("stage") == prediction["lane1FlyStage"]
    )


def tokoname_fly_tickets_v4_is_complete(prediction: dict) -> bool:
    try:
        validate_fly_tickets_v4(
            prediction.get("flyPrediction") or {},
            allow_waiting=False,
        )
    except (KeyError, TypeError, ValueError):
        return False
    return True


def publish_tokoname_predictions(staging_root: Path, repo_root: Path) -> dict:
    manifest_path = repo_root / "data" / "manifest.json"
    if not manifest_path.is_file():
        return {"status": "not_ready", "reason": "manifest_missing", "paths": []}

    manifest = load_json(manifest_path)
    venue = next(
        (
            item
            for item in manifest.get("venues") or []
            if item.get("slug") == TOKONAME
        ),
        None,
    )
    if not venue or venue.get("open") is not True:
        return {
            "status": "not_ready",
            "reason": "tokoname_not_running",
            "paths": [],
        }

    compact_date = str(manifest.get("dateDir") or "")
    target_date = str(manifest.get("date") or "")
    if not compact_date or not target_date:
        return {"status": "not_ready", "reason": "manifest_date_missing", "paths": []}

    staged_path = staging_root / "venues" / TOKONAME / f"{compact_date}.json"
    if not staged_path.is_file():
        return {
            "status": "not_ready",
            "reason": "staged_prediction_missing",
            "paths": [],
        }

    staged = load_json(staged_path)
    staged_races = race_index(staged)
    if (
        staged.get("venueId") != TOKONAME
        or staged.get("date") != target_date
        or set(staged_races) != set(range(1, 13))
    ):
        return {
            "status": "not_ready",
            "reason": "staged_prediction_identity_invalid",
            "paths": [],
        }
    publishable = {}
    rejected_races: dict[int, str] = {}
    for race_no in range(1, 13):
        prediction = staged_races[race_no].get("prediction")
        if not isinstance(prediction, dict) or prediction.get("status") != "ready":
            rejected_races[race_no] = "prediction_not_ready"
            continue
        try:
            validate_site_prediction(prediction)
        except (KeyError, TypeError, ValueError) as exc:
            rejected_races[race_no] = f"site_prediction_invalid:{type(exc).__name__}"
            continue
        if not tokoname_lane1_fly_is_complete(prediction):
            rejected_races[race_no] = "lane1_fly_incomplete"
            continue
        if not tokoname_fly_tickets_v4_is_complete(prediction):
            rejected_races[race_no] = "fly_tickets_v4_incomplete"
            continue
        publishable[race_no] = {
            "prediction": prediction,
            "predictionPre": staged_races[race_no].get("predictionPre"),
        }
    if not publishable:
        return {
            "status": "not_ready",
            "reason": "no_publishable_predictions",
            "rejected_races": rejected_races,
            "paths": [],
        }

    dated_relative = Path("data") / "venues" / TOKONAME / f"{compact_date}.json"
    latest_relative = Path("data") / "venues" / TOKONAME / "latest.json"
    dated_path = repo_root / dated_relative
    latest_path = repo_root / latest_relative
    if not dated_path.is_file():
        return {
            "status": "not_ready",
            "reason": "published_morning_json_missing",
            "paths": [],
        }

    destination = load_json(dated_path)
    destination_races = race_index(destination)
    if (
        destination.get("venueId") != TOKONAME
        or destination.get("date") != target_date
        or set(destination_races) != set(range(1, 13))
    ):
        return {
            "status": "not_ready",
            "reason": "published_morning_json_invalid",
            "paths": [],
        }

    latest = load_json(latest_path) if latest_path.is_file() else deepcopy(destination)
    if (
        latest.get("venueId") != TOKONAME
        or latest.get("date") != target_date
        or set(race_index(latest)) != set(range(1, 13))
    ):
        latest = deepcopy(destination)

    changed_races = []
    merged_documents = []
    for original in (destination, latest):
        merged = deepcopy(original)
        merged_races = race_index(merged)
        for race_no, staged_predictions in publishable.items():
            prediction = staged_predictions["prediction"]
            if merged_races[race_no].get("prediction") != prediction:
                merged_races[race_no]["prediction"] = deepcopy(prediction)
                if race_no not in changed_races:
                    changed_races.append(race_no)
            preliminary = staged_predictions.get("predictionPre")
            if is_valid_preliminary_prediction(preliminary):
                if merged_races[race_no].get("predictionPre") != preliminary:
                    merged_races[race_no]["predictionPre"] = deepcopy(preliminary)
                    if race_no not in changed_races:
                        changed_races.append(race_no)
        merged["engine"] = "tokoname_engine"
        merged["engineVersion"] = "1.6"
        merged["predictionStatus"] = "ready"
        merged["predictionReason"] = None
        if without_prediction_fields(merged) != without_prediction_fields(original):
            raise RuntimeError("tokoname_non_prediction_fields_changed")
        merged_documents.append(merged)
    merged_dated, merged_latest = merged_documents

    updated_manifest = deepcopy(manifest)
    updated_venue = next(
        item
        for item in updated_manifest.get("venues") or []
        if item.get("slug") == TOKONAME
    )
    updated_venue["predictionAvailable"] = True
    updated_venue["prediction_available"] = True
    updated_venue["predictionStatus"] = "ready"
    updated_venue["prediction_status"] = "ready"
    updated_venue["predictionReason"] = ""
    updated_venue["prediction_reason"] = ""
    updated_venue["availabilityReason"] = "ok"

    if (
        load_json(dated_path) == merged_dated
        and latest_path.is_file()
        and load_json(latest_path) == merged_latest
        and load_json(manifest_path) == updated_manifest
    ):
        return {
            "status": "unchanged",
            "reason": "already_published",
            "date": target_date,
            "published_races": [],
            "available_races": sorted(publishable),
            "paths": [],
        }

    atomic_write_json(dated_path, merged_dated)
    atomic_write_json(latest_path, merged_latest)
    atomic_write_json(manifest_path, updated_manifest)
    return {
        "status": "published",
        "reason": "ok",
        "date": target_date,
        "published_races": sorted(changed_races),
        "available_races": sorted(publishable),
        "paths": [
            str(dated_relative),
            str(latest_relative),
            "data/manifest.json",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Optional batched Git backup for live JSON")
    parser.add_argument("--push", action="store_true")
    parser.add_argument(
        "--venue",
        action="append",
        type=venue_slug,
        help="Publish only the selected venue; repeat for an atomic multi-venue run.",
    )
    args = parser.parse_args()
    config = load_config()
    live_root = resolve_root(config, "live_output_root")
    publish_repo = resolve_root(config, "publish_repo_root")
    lock_path = resolve_root(config, "publish_lock_path")
    with process_lock(lock_path) as acquired:
        if not acquired:
            print("Another live publisher is running.")
            return 0
        if not (publish_repo / ".git").is_dir():
            print(f"Publisher repository is not initialized: {publish_repo}")
            return 2
        if args.push:
            try:
                clean_before_publish = repository_is_clean(publish_repo)
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            if clean_before_publish:
                rebased, rebase_message = rebase_onto_origin_main(publish_repo)
                if not rebased:
                    print(rebase_message, file=sys.stderr)
                    return 1
            else:
                print(
                    "Publisher has local generated changes; deferring upstream "
                    "sync until after the local commit.",
                    file=sys.stderr,
                )
        selected_venues = list(dict.fromkeys(args.venue or []))
        copied = sum(
            copy_changed_live_files(live_root, publish_repo, venue)
            for venue in selected_venues
        ) if selected_venues else copy_changed_live_files(live_root, publish_repo)
        if not selected_venues or TOKONAME in selected_venues:
            tokoname = publish_tokoname_predictions(
                ROOT / "runtime" / "predictions",
                publish_repo,
            )
            print(f"Tokoname prediction publish: {tokoname['status']} ({tokoname['reason']})")
        else:
            tokoname = {"status": "not_ready", "reason": "venue_scoped_publish", "paths": []}
        # Stage raw live JSON and generated public venue JSON.
        # Venue apply scripts modify data/venues before this publisher runs.
        generated_paths = generated_publish_paths(live_root, selected_venues)
        for generated_path in generated_paths:
            candidate = publish_repo / generated_path
            if candidate.exists():
                staged = run(
                    ["git", "add", "-f", generated_path],
                    publish_repo,
                )
                if staged.returncode:
                    print(staged.stderr)
                    return staged.returncode

        for path in tokoname["paths"]:
            staged = run(["git", "add", "-f", path], publish_repo)
            if staged.returncode:
                print(staged.stderr)
                return staged.returncode
        try:
            invalid_messages = isolate_invalid_staged_json(publish_repo)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if invalid_messages:
            print(
                "Publish aborted because staged JSON is invalid.",
                file=sys.stderr,
            )
            return 1
        if run(["git", "diff", "--cached", "--quiet"], publish_repo).returncode == 0:
            print("No publishable data changes.")
            return 0
        stamp = time.strftime("%Y-%m-%d %H:%M")
        if selected_venues:
            labels = ", ".join(venue.title() for venue in selected_venues)
            message = f"Update {labels} live data {stamp} ({copied} files)"
        elif tokoname["status"] == "published" and copied:
            message = f"Update live data and Tokoname predictions {stamp}"
        elif tokoname["status"] == "published":
            message = f"Publish Tokoname predictions {tokoname['date']}"
        else:
            message = f"Update live race data {stamp} ({copied} files)"
        commit = run(
            ["git", "commit", "-m", message],
            publish_repo,
        )
        if commit.returncode:
            print(commit.stderr)
            return commit.returncode
        if args.push:
            rebased, rebase_message = rebase_onto_origin_main(publish_repo)
            if not rebased:
                print(rebase_message, file=sys.stderr)
                return 1
            pushed = run(["git", "push", "origin", "HEAD:main"], publish_repo)
            if pushed.returncode:
                rebased, rebase_message = rebase_onto_origin_main(publish_repo)
                if not rebased:
                    print(rebase_message, file=sys.stderr)
                    return 1
                pushed = run(["git", "push", "origin", "HEAD:main"], publish_repo)
                if pushed.returncode:
                    print(pushed.stderr, file=sys.stderr)
                    return pushed.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
