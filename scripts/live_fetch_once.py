from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import subprocess
import sys
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from detect_active_venues import detect_active_venues
from fetch_live_race import DomainThrottle, LiveSourceClient, fetch_and_save_race
from live_common import (
    CONFIG_PATH,
    ROOT,
    configure_logging,
    is_fetch_window,
    load_config,
    normalize_now,
    now_local,
    process_lock,
    resolve_root,
)
from select_target_races import select_target_races
from sync_morning_data import ensure_current_morning_data


PUBLISHER_REPO = Path("/opt/sinz-edge/runtime/publisher-repo")
HEIWAJIMA_LIVE_APPLIER = PUBLISHER_REPO / "automation" / "apply_heiwajima_live_v1.py"
HEIWAJIMA_DATA_ROOT = PUBLISHER_REPO / "data"
ASHIYA_LIVE_APPLIER = PUBLISHER_REPO / "automation" / "apply_ashiya_live_v1.py"
ASHIYA_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_ashiya_v16_live.py"
ASHIYA_DATA_ROOT = PUBLISHER_REPO / "data"
TODA_LIVE_APPLIER = PUBLISHER_REPO / "automation" / "apply_toda_live_v5.py"
TODA_DATA_ROOT = PUBLISHER_REPO / "data"
WAKAMATSU_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_wakamatsu_v2_3_live.py"
WAKAMATSU_V3_STAGING_RUNNER = PUBLISHER_REPO / "automation" / "run_wakamatsu_v3_staging.py"
WAKAMATSU_FLY_V1_SHADOW_RUNNER = PUBLISHER_REPO / "automation" / "run_wakamatsu_fly_v1_shadow.py"
WAKAMATSU_DATA_ROOT = PUBLISHER_REPO / "data"
BIWAKO_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_biwako_v1_2.py"
BIWAKO_DATA_ROOT = PUBLISHER_REPO / "data"
FUKUOKA_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_fukuoka_v1.py"
FUKUOKA_DATA_ROOT = PUBLISHER_REPO / "data"
OMURA_LIVE_APPLIER = PUBLISHER_REPO / "automation" / "apply_omura_v1.py"
OMURA_DATA_ROOT = PUBLISHER_REPO / "data"
KARATSU_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_karatsu_v1_live.py"
KARATSU_DATA_ROOT = PUBLISHER_REPO / "data"
NARUTO_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_naruto_v5.py"
NARUTO_DATA_ROOT = PUBLISHER_REPO / "data"
KIRYU_LIVE_RUNNER = PUBLISHER_REPO / "automation" / "run_kiryu_v1.py"
KIRYU_DATA_ROOT = PUBLISHER_REPO / "data"
TOKONAME_PREDICTION_WORKER = ROOT / "scripts" / "tokoname_prediction_worker.py"

SHIMONOSEKI_LIVE_APPLIER = PUBLISHER_REPO / "automation" / "apply_shimonoseki_live_v6_1.py"
SHIMONOSEKI_DATA_ROOT = PUBLISHER_REPO / "data"


def run_tokoname_prediction_worker(
    config: dict[str, Any],
    target_date: str,
    live_root: Path,
    output_root: Path,
    *,
    race_numbers: list[int] | None = None,
) -> dict[str, Any]:
    """Run one Tokoname prediction in a fresh interpreter.

    Keeping all Tokoname engine imports in this child guarantees that the next
    prediction after an atomic engine release observes the newly installed
    code and model files.  The child owns the engine lock for its whole run.
    """
    command = [
        sys.executable,
        str(TOKONAME_PREDICTION_WORKER),
        "--date",
        target_date,
        "--morning-root",
        str(resolve_root(config, "morning_data_root")),
        "--live-root",
        str(live_root),
        "--output-root",
        str(output_root),
        "--lock-path",
        str(ROOT / "run" / "venues" / "tokoname-engine.lock"),
    ]
    if race_numbers:
        command.extend(("--races", ",".join(str(number) for number in race_numbers)))
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=150,
        check=False,
    )
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "tokoname_worker_invalid_output: "
            f"exit={completed.returncode} stderr={completed.stderr.strip()}"
        ) from exc
    if completed.returncode == 75 and report.get("status") == "busy":
        return report
    if completed.returncode != 0:
        raise RuntimeError(
            "tokoname_worker_failed: "
            f"exit={completed.returncode} report={report} stderr={completed.stderr.strip()}"
        )
    return report


def shimonoseki_final_inputs_complete(
    race_dir: Path,
    items: dict[str, Any],
) -> bool:
    required = ("direct", "exhibition", "original_exhibition")
    if all(
        (items.get(name) or {}).get("complete") is True
        and (items.get(name) or {}).get("status") == "complete"
        for name in required
    ):
        return True
    for name in required:
        try:
            document = json.loads((race_dir / f"{name}.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if document.get("complete") is not True or document.get("status") != "complete":
            return False
    return True


def stage_tokoname_preliminary_after_morning_sync(
    config: dict[str, Any],
    target_date: str,
    manifest_path: Path,
    live_root: Path,
    logger: Any,
    *,
    prediction_output_root: Path | None = None,
) -> dict[str, Any] | None:
    morning_root = resolve_root(config, "morning_data_root")
    output_root = prediction_output_root or ROOT / "runtime" / "predictions"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        venue = next(
            (
                item
                for item in manifest.get("venues") or []
                if item.get("slug") == "tokoname"
            ),
            None,
        )
        if (
            manifest.get("date") != target_date
            or not venue
            or venue.get("open") is not True
            or venue.get("date") != target_date
        ):
            return None

        data_path = str(venue.get("dataPath") or "")
        if not data_path or not (morning_root / data_path).is_file():
            return None

        report = run_tokoname_prediction_worker(
            config,
            target_date,
            live_root,
            output_root,
        )
        if report.get("status") == "preliminary":
            logger.info(
                json.dumps(report, ensure_ascii=False),
                extra={
                    "event": "tokoname_preliminary_staged",
                    "venue": "tokoname",
                    "phase": "preliminary",
                },
            )
        return report
    except Exception as exc:
        logger.error(
            f"{type(exc).__name__}: {exc}",
            extra={
                "event": "tokoname_preliminary_staging_failed",
                "venue": "tokoname",
            },
        )
        return {
            "status": "error",
            "date": target_date,
            "written": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


async def apply_heiwajima_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    if target.get("venue") != "heiwajima":
        return
    if fetch_result.get("error"):
        return

    items = fetch_result.get("items") or {}
    required = ("direct", "exhibition", "original_exhibition")
    if not all((items.get(name) or {}).get("complete") is True for name in required):
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(HEIWAJIMA_LIVE_APPLIER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(HEIWAJIMA_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "heiwajima_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return

    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "heiwajima_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )


async def apply_karatsu_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> bool:
    if target.get("venue") != "karatsu":
        return False
    items = fetch_result.get("items") or {}
    if target.get("fetch_live") is False and not any(
        name in items for name in ("direct", "exhibition", "original_exhibition")
    ):
        return False
    try:
        saved = {
            name: json.loads((race_dir / f"{name}.json").read_text(encoding="utf-8"))
            for name in ("direct", "exhibition", "original_exhibition")
        }
    except (OSError, ValueError):
        return False
    if not all(
        document.get("complete") is True
        and document.get("status") == "complete"
        for document in saved.values()
    ):
        return False

    # Reduced LIVE data must not trigger a new final prediction after closing.
    if (saved["original_exhibition"].get("data") or {}).get("lap_time_missing") is True:
        try:
            from zoneinfo import ZoneInfo
            cutoff = datetime.fromisoformat(f"{target['date']}T{target['deadline']}:00").replace(tzinfo=ZoneInfo("Asia/Tokyo"))
            if datetime.now(cutoff.tzinfo) >= cutoff:
                return False
        except (KeyError, TypeError, ValueError):
            return False

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(KARATSU_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(KARATSU_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "karatsu_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return False
    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "karatsu_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )
    try:
        report = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return report.get("status") == "complete"

async def apply_kiryu_live_prediction(target, race_dir, fetch_result, logger) -> bool:
    if target.get("venue") != "kiryu":
        return False
    log_context = {"venue": "kiryu", "race_no": target["race_no"]}
    if fetch_result.get("error"):
        logger.warning(
            "Kiryu LIVE prediction kept preliminary: fetch failed",
            extra={
                "event": "kiryu_live_prediction_waiting",
                "reason": "fetch_error",
                **log_context,
            },
        )
        return False
    required = ("direct", "exhibition", "original_exhibition")
    try:
        saved = {
            name: json.loads((race_dir / f"{name}.json").read_text(encoding="utf-8"))
            for name in required
        }
    except (OSError, ValueError) as exc:
        logger.warning(
            "Kiryu LIVE prediction kept preliminary: saved input unavailable",
            extra={
                "event": "kiryu_live_prediction_waiting",
                "reason": f"saved_input_{type(exc).__name__}",
                **log_context,
            },
        )
        return False
    direct = saved["direct"].get("data") or {}
    exhibition = (saved["exhibition"].get("data") or {}).get("entries") or []
    original = (saved["original_exhibition"].get("data") or {}).get("entries") or []
    readiness = {
        "direct": (
            len(direct.get("racers") or []) == 6
            and sorted(direct.get("actual_entry") or []) == list(range(1, 7))
            and direct.get("wind_speed") is not None
        ),
        "exhibition": (
            len(exhibition) == 6
            and {int(row.get("lane") or 0) for row in exhibition} == set(range(1, 7))
            and all(row.get("exhibition_course") is not None for row in exhibition)
        ),
        "original_exhibition": (
            len(original) == 6
            and {int(row.get("lane") or 0) for row in original} == set(range(1, 7))
            and all(row.get("straight_time") is not None for row in original)
        ),
    }
    incomplete = [name for name, ready in readiness.items() if not ready]
    if incomplete:
        logger.info(
            "Kiryu LIVE prediction kept preliminary: required input incomplete",
            extra={
                "event": "kiryu_live_prediction_waiting",
                "reason": "required_input_incomplete",
                "incomplete_inputs": incomplete,
                **log_context,
            },
        )
        return False
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(KIRYU_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--stage",
        "live",
        "--data-root",
        str(KIRYU_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={"event": "kiryu_live_prediction_failed", **log_context},
        )
        return False
    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={"event": "kiryu_live_prediction_complete", **log_context},
    )
    return True


async def apply_naruto_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> bool:
    if target.get("venue") != "naruto" or fetch_result.get("error"):
        return False
    prediction_changed = False
    items = fetch_result.get("items") or {}
    required = ("direct", "exhibition", "original_exhibition")
    # A late source can complete in a later fetch cycle than the other LIVE
    # inputs. Re-evaluate the authoritative saved documents every time instead
    # of requiring all three to be reported complete in the current result.
    saved_inputs: dict[str, dict[str, Any]] = {}
    for name in required:
        try:
            saved_inputs[name] = json.loads(
                (race_dir / f"{name}.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            saved_inputs[name] = {}
    live_complete = all(
        saved_inputs[name].get("complete") is True
        and saved_inputs[name].get("status") == "complete"
        for name in required
    )
    live_updated = any((items.get(name) or {}).get("changed") is True for name in required)
    if live_complete and (live_updated or target.get("naruto_live_backfill") is True):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(NARUTO_LIVE_RUNNER),
            "--date", str(target["date"]),
            "--race", str(target["race_no"]),
            "--stage", "live",
            "--data-root", str(NARUTO_DATA_ROOT),
            "--live-root", str(race_dir),
            cwd=str(PUBLISHER_REPO),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            logger.error(
                stderr.decode("utf-8", errors="replace").strip(),
                extra={
                    "event": "naruto_live_prediction_failed",
                    "venue": "naruto",
                    "race_no": target["race_no"],
                },
            )
            return False
        logger.info(
            stdout.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "naruto_live_prediction_complete",
                "venue": "naruto",
                "race_no": target["race_no"],
            },
        )
        marker = {
            "date": str(target["date"]),
            "venue": "naruto",
            "race_no": int(target["race_no"]),
            "stage": "live",
            "status": "complete",
        }
        marker_path = race_dir / "prediction_status.json"
        temporary_marker = marker_path.with_suffix(".json.tmp")
        temporary_marker.write_text(
            json.dumps(marker, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary_marker.replace(marker_path)
        prediction_changed = True

    if (items.get("result") or {}).get("complete") is not True:
        return prediction_changed
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(NARUTO_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--stage",
        "result",
        "--data-root",
        str(NARUTO_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "naruto_result_evaluation_failed",
                "venue": "naruto",
                "race_no": target["race_no"],
            },
        )
        return prediction_changed
    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "naruto_result_evaluation_complete",
            "venue": "naruto",
            "race_no": target["race_no"],
        },
    )
    return prediction_changed

async def apply_ashiya_live_data(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    if target.get("venue") != "ashiya":
        return
    if fetch_result.get("error"):
        return

    items = fetch_result.get("items") or {}
    required = ("direct", "exhibition", "original_exhibition")

    if not all(
        (items.get(name) or {}).get("complete") is True
        and (items.get(name) or {}).get("status") == "complete"
        for name in required
    ):
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(ASHIYA_LIVE_APPLIER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(ASHIYA_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "ashiya_live_apply_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return

    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "ashiya_live_applied",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )

    prediction_process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(ASHIYA_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(ASHIYA_DATA_ROOT),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    prediction_stdout, prediction_stderr = (
        await prediction_process.communicate()
    )

    if prediction_process.returncode != 0:
        logger.error(
            prediction_stderr.decode(
                "utf-8",
                errors="replace",
            ).strip(),
            extra={
                "event": "ashiya_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return

    logger.info(
        prediction_stdout.decode(
            "utf-8",
            errors="replace",
        ).strip(),
        extra={
            "event": "ashiya_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )


async def apply_toda_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    if target.get("venue") != "toda":
        return
    if fetch_result.get("error"):
        return

    items = fetch_result.get("items") or {}
    required = ("direct", "exhibition")
    if not all(
        (items.get(name) or {}).get("complete") is True
        and (items.get(name) or {}).get("status") == "complete"
        for name in required
    ):
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(TODA_LIVE_APPLIER),
        "--date",
        str(target["date"]),
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(TODA_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "toda_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return

    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "toda_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )


async def apply_biwako_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    if target.get("venue") != "biwako" or fetch_result.get("error"):
        return

    items = fetch_result.get("items") or {}
    # Biwako sometimes publishes all six original-exhibition rows without
    # lap_time.  The runner validates whether those partial rows are usable;
    # do not block the final review before it gets that chance.
    required = ("direct", "exhibition")
    if not all(
        (items.get(name) or {}).get("complete") is True
        and (items.get(name) or {}).get("status") == "complete"
        for name in required
    ):
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(BIWAKO_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--stage",
        "final",
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(BIWAKO_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "biwako_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return

    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "biwako_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )


async def apply_fukuoka_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    if target.get("venue") != "fukuoka" or fetch_result.get("error"):
        return

    items = fetch_result.get("items") or {}
    required = ("direct", "exhibition", "original_exhibition")
    if not all(
        (items.get(name) or {}).get("complete") is True
        and (items.get(name) or {}).get("status") == "complete"
        for name in required
    ):
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(FUKUOKA_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--stage",
        "final",
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(FUKUOKA_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "fukuoka_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return
    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "fukuoka_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )


async def apply_omura_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    # Post-deadline recovery is for data completeness, never a new prediction.
    if target.get("original_only"):
        return
    if target.get("venue") != "omura" or fetch_result.get("error"):
        return

    # Saved documents remain authoritative even on cycles that only refresh odds.
    saved = {}
    for name in ("direct", "exhibition", "original_exhibition"):
        try:
            saved[name] = json.loads((race_dir / f"{name}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
    if not all(
        saved[name].get("complete") is True and saved[name].get("status") == "complete"
        for name in ("direct", "exhibition")
    ):
        return
    original = saved["original_exhibition"]
    if not (original.get("complete") is True and original.get("status") == "complete"):
        entries = (original.get("data") or {}).get("entries") or []
        if original.get("status") != "partial" or len(entries) != 6 or any(
            not isinstance(row, dict)
            or row.get("straight_time") is None
            or row.get("turn_time") is None
            for row in entries
        ):
            return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(OMURA_LIVE_APPLIER),
        "--date",
        str(target["date"]),
        "--stage",
        "final",
        "--race",
        str(target["race_no"]),
        "--data-root",
        str(OMURA_DATA_ROOT),
        "--live-root",
        str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "omura_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return
    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "omura_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
        },
    )


async def apply_omura_live_odds(
    target: dict[str, Any],
    race_dir: Path,
    logger: Any,
) -> None:
    if target.get("venue") != "omura":
        return
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(PUBLISHER_REPO / "automation" / "apply_omura_odds.py"),
        "--date", str(target["date"]),
        "--race", str(target["race_no"]),
        "--data-root", str(OMURA_DATA_ROOT),
        "--live-root", str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    log = logger.error if process.returncode else logger.info
    log(
        (stderr if process.returncode else stdout).decode("utf-8", errors="replace").strip(),
        extra={"event": "omura_live_odds_failed" if process.returncode else "omura_live_odds_complete",
               "venue": "omura", "race_no": target["race_no"]},
    )


async def apply_wakamatsu_live_prediction(
    target: dict[str, Any],
    fetch_result: dict[str, Any],
    logger: Any,
    race_dir: Path | None = None,
) -> None:
    if target.get("venue") != "wakamatsu" or fetch_result.get("error"):
        return

    items = fetch_result.get("items") or {}
    required = ("direct", "exhibition", "original_exhibition")
    if race_dir is not None:
        if not any(name in items for name in required):
            return
        try:
            saved = {name: json.loads((race_dir / f"{name}.json").read_text(encoding="utf-8")) for name in required}
        except (OSError, ValueError):
            return
        if not all(doc.get("complete") is True and doc.get("status") == "complete" for doc in saved.values()):
            return
    elif not all(
        (items.get(name) or {}).get("complete") is True
        and (items.get(name) or {}).get("status") == "complete"
        for name in required
    ):
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(WAKAMATSU_LIVE_RUNNER),
        "--date",
        str(target["date"]),
        "--data-root",
        str(WAKAMATSU_DATA_ROOT),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "wakamatsu_live_prediction_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return

    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "wakamatsu_live_prediction_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
            "odds_used_for_probability": False,
        },
    )

    shadow_output_root = (
        os.environ.get("WAKAMATSU_FLY_V1_SHADOW_OUTPUT_ROOT", "").strip()
        or "/opt/sinz-edge/logs/wakamatsu-fly-v1"
    )
    if shadow_output_root:
        shadow_process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(WAKAMATSU_FLY_V1_SHADOW_RUNNER),
            "--date",
            str(target["date"]),
            "--data-root",
            str(WAKAMATSU_DATA_ROOT),
            "--output-root",
            shadow_output_root,
            "--publish",
            cwd=str(PUBLISHER_REPO),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        shadow_stdout, shadow_stderr = await shadow_process.communicate()
        shadow_log = logger.error if shadow_process.returncode else logger.info
        shadow_log(
            (shadow_stderr if shadow_process.returncode else shadow_stdout)
            .decode("utf-8", errors="replace")
            .strip(),
            extra={
                "event": (
                    "wakamatsu_fly_v1_production_failed"
                    if shadow_process.returncode
                    else "wakamatsu_fly_v1_production_complete"
                ),
                "venue": target["venue"],
                "race_no": target["race_no"],
                "production_written": shadow_process.returncode == 0,
            },
        )

    staging_output_root = os.environ.get("WAKAMATSU_V3_STAGING_OUTPUT_ROOT", "").strip()
    if not staging_output_root:
        return
    staging_process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(WAKAMATSU_V3_STAGING_RUNNER),
        "--date",
        str(target["date"]),
        "--data-root",
        str(WAKAMATSU_DATA_ROOT),
        "--output-root",
        staging_output_root,
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    staging_stdout, staging_stderr = await staging_process.communicate()
    if staging_process.returncode != 0:
        logger.error(
            staging_stderr.decode("utf-8", errors="replace").strip(),
            extra={
                "event": "wakamatsu_v3_staging_failed",
                "venue": target["venue"],
                "race_no": target["race_no"],
            },
        )
        return
    logger.info(
        staging_stdout.decode("utf-8", errors="replace").strip(),
        extra={
            "event": "wakamatsu_v3_staging_complete",
            "venue": target["venue"],
            "race_no": target["race_no"],
            "production_written": False,
        },
    )


async def apply_shimonoseki_live_prediction(
    target: dict[str, Any],
    race_dir: Path,
    fetch_result: dict[str, Any],
    logger: Any,
) -> None:
    if target.get("venue") != "shimonoseki" or fetch_result.get("error"):
        return
    items = fetch_result.get("items") or {}
    if not shimonoseki_final_inputs_complete(race_dir, items):
        return
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SHIMONOSEKI_LIVE_APPLIER),
        "--date", str(target["date"]),
        "--race", str(target["race_no"]),
        "--data-root", str(SHIMONOSEKI_DATA_ROOT),
        "--live-root", str(race_dir),
        cwd=str(PUBLISHER_REPO),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        logger.error(
            stderr.decode("utf-8", errors="replace").strip(),
            extra={"event":"shimonoseki_live_prediction_failed","venue":"shimonoseki","race_no":target["race_no"]},
        )
        return
    logger.info(
        stdout.decode("utf-8", errors="replace").strip(),
        extra={"event":"shimonoseki_live_prediction_complete","venue":"shimonoseki","race_no":target["race_no"],"odds_used_for_probability":False},
    )

def stage_tokoname_results(
    config: dict[str, Any],
    target_date: str,
    live_root: Path,
    results: list[dict[str, Any]],
    logger: Any,
) -> dict[str, Any] | None:
    race_numbers = sorted(
        {
            int(result["target"]["race_no"])
            for result in results
            if result.get("target", {}).get("venue") == "tokoname"
        }
    )
    if not race_numbers:
        return None
    try:
        report = run_tokoname_prediction_worker(
            config,
            target_date,
            live_root,
            ROOT / "runtime" / "predictions",
            race_numbers=race_numbers,
        )
        if report.get("engine_invoked_races"):
            logger.info(
                json.dumps(report, ensure_ascii=False),
                extra={
                    "event": "tokoname_existing_engine_recalculated",
                    "venue": "tokoname",
                    "phase": "final",
                    "races": report["engine_invoked_races"],
                    "odds_used_for_probability": False,
                },
            )
        return report
    except Exception as exc:
        logger.error(
            f"{type(exc).__name__}: {exc}",
            extra={"event": "tokoname_prediction_staging_failed", "venue": "tokoname"},
        )
        return {
            "status": "error",
            "date": target_date,
            "requested_races": race_numbers,
            "written": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


async def _launch_browser(playwright: Any, config: dict[str, Any], logger: Any) -> Any:
    last_error = None
    for attempt in range(1, config["max_retries"] + 1):
        if not is_fetch_window(None, config):
            raise RuntimeError("fetch window closed before browser launch")
        try:
            return await playwright.chromium.launch(headless=True)
        except Exception as exc:
            last_error = exc
            logger.warning(str(exc), extra={"event": "browser_retry", "attempt": attempt})
            if attempt < config["max_retries"] and is_fetch_window(None, config):
                await asyncio.sleep((2 ** (attempt - 1)) + random.uniform(0.2, 1.0))
    raise RuntimeError(f"browser launch failed: {last_error}")


PRIORITY_DISPLAY_ITEMS = ("direct", "exhibition", "original_exhibition")


def fukuoka_display_data_changed(results: list[dict[str, Any]]) -> bool:
    return display_data_changed(results, "fukuoka")


def display_data_changed(
    results: list[dict[str, Any]],
    venue: str,
) -> bool:
    return any(
        result.get("target", {}).get("venue") == venue
        and (
            result.get("prediction_changed") is True
            or any(
                (result.get("items", {}).get(item) or {}).get("changed") is True
                for item in PRIORITY_DISPLAY_ITEMS
            )
        )
        for result in results
    )


def changed_priority_display_venues(
    results: list[dict[str, Any]],
    priority_venues: set[str],
) -> list[str]:
    return sorted(
        venue for venue in priority_venues if display_data_changed(results, venue)
    )


def changed_live_venues(results: list[dict[str, Any]]) -> list[str]:
    """Return every venue whose public LIVE tree may need publishing."""
    return sorted(
        {
            str(result.get("target", {}).get("venue"))
            for result in results
            if result.get("target", {}).get("venue")
            and (
                result.get("changed") is True
                or result.get("prediction_changed") is True
            )
        }
    )


def completed_original_exhibition_changed(result: dict[str, Any]) -> bool:
    """Prioritize only newly saved, verified original exhibition measurements."""
    item = (result.get("items") or {}).get("original_exhibition") or {}
    return item.get("changed") is True and item.get("complete") is True


@asynccontextmanager
async def wait_for_publisher_lock(
    lock_path: Path,
    *,
    attempts: int = 60,
    delay_seconds: float = 0.5,
):
    """Serialize prediction writes with both scheduled and immediate Git publishes."""
    for attempt in range(1, attempts + 1):
        with process_lock(lock_path) as acquired:
            if acquired:
                yield
                return
        if attempt < attempts:
            await asyncio.sleep(delay_seconds)
    raise TimeoutError("live publisher lock remained busy")


def venue_batches_by_priority(
    by_venue: dict[str, list[dict[str, Any]]],
    priority_venues: str | set[str],
) -> list[list[dict[str, Any]]]:
    if isinstance(priority_venues, str):
        priority_venues = {priority_venues}
    return sorted(
        by_venue.values(),
        key=lambda items: items[0].get("venue") not in priority_venues,
    )


async def publish_priority_display_data(
    logger: Any,
    venues: list[str],
) -> dict[str, Any]:
    process = None
    message = ""
    for attempt in range(1, 7):
        venue_args = [arg for venue in venues for arg in ("--venue", venue)]
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(ROOT / "scripts" / "publish_live_data.py"),
            "--push",
            *venue_args,
            cwd=str(ROOT),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        message = (stdout + stderr).decode("utf-8", errors="replace").strip()
        if "Another live publisher is running." not in message:
            break
        if attempt < 6:
            await asyncio.sleep(5)
    assert process is not None
    locked = "Another live publisher is running." in message
    succeeded = process.returncode == 0 and not locked
    log = logger.info if succeeded else logger.error
    log(
        message,
        extra={
            "event": (
                "priority_immediate_publish_complete"
                if succeeded
                else "priority_immediate_publish_failed"
            ),
            "venue": ",".join(venues),
            "attempt": attempt,
        },
    )
    return {
        "status": "completed" if succeeded else "failed",
        "returncode": process.returncode,
        "attempts": attempt,
        "venues": venues,
    }


async def publish_fukuoka_display_data(logger: Any) -> dict[str, Any]:
    return await publish_priority_display_data(logger, ["fukuoka"])


async def run_once(
    config: dict[str, Any],
    now: datetime | None = None,
    manifest_path: Path | None = None,
    output_root: Path | None = None,
    dry_run: bool = False,
    venue_filter: set[str] | None = None,
) -> dict[str, Any]:
    current = normalize_now(now, config)
    logger = configure_logging(config)
    if not is_fetch_window(current, config):
        return {"status": "outside_window", "changed": False, "targets": []}
    today = current.date().isoformat()
    target_root = output_root or resolve_root(config, "live_output_root")
    manifest = manifest_path or ensure_current_morning_data(config, today, logger)
    if not dry_run:
        await asyncio.to_thread(
            stage_tokoname_preliminary_after_morning_sync,
            config,
            today,
            manifest,
            target_root,
            logger,
        )
    active = detect_active_venues(manifest, today)
    if venue_filter is not None:
        active = [venue for venue in active if venue.get("slug") in venue_filter]
    targets = []
    for venue in active:
        targets.extend(select_target_races(venue, current, config, target_root))
    if not targets:
        return {"status": "no_target_races", "changed": False, "active_venues": [v["slug"] for v in active], "targets": []}
    if dry_run:
        return {
            "status": "dry_run",
            "changed": False,
            "targets": [
                {
                    "venue": target["venue"],
                    "race_no": target["race_no"],
                    "deadline": target["deadline"],
                }
                for target in targets
            ],
        }

    from playwright.async_api import async_playwright

    lock_path = resolve_root(config, "lock_path")
    by_venue: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for target in targets:
        by_venue[target["venue"]].append(target)
    semaphore = asyncio.Semaphore(config["max_parallel_venues"])
    publisher_mutation_lock = asyncio.Lock()
    publish_lock_path = resolve_root(config, "publish_lock_path")
    throttle = DomainThrottle(float(config["domain_interval_seconds"]))
    results = []

    async with async_playwright() as playwright:
        browser = await _launch_browser(playwright, config, logger)
        try:
            async def run_venue(venue_targets: list[dict[str, Any]]) -> None:
                async with semaphore:
                    venue = venue_targets[0]["venue"]
                    venue_lock = lock_path.parent / "venues" / f"{venue}.lock"
                    with process_lock(venue_lock) as venue_acquired:
                        if not venue_acquired:
                            logger.info(
                                "venue fetch already running",
                                extra={"event": "venue_lock_skip", "venue": venue},
                            )
                            return
                        context = await browser.new_context(user_agent=config["source_user_agent"])
                        try:
                            client = LiveSourceClient(context, config, logger, throttle)
                            for target in venue_targets:
                                if not is_fetch_window(None, config):
                                    break
                                result = await fetch_and_save_race(client, target, target_root, config, logger)
                                results.append(result)
                                race_dir = (
                                    target_root
                                    / target["date"]
                                    / target["venue"]
                                    / f"{target['race_no']:02d}"
                                )
                                # All prediction generators write into the publisher
                                # repository.  Share its process lock so scheduled Git
                                # publishing can never commit a half-written prediction.
                                async with publisher_mutation_lock:
                                    async with wait_for_publisher_lock(publish_lock_path):
                                        tokoname_staging = await asyncio.to_thread(
                                            stage_tokoname_results,
                                            config, today, target_root, [result], logger
                                        )
                                        if tokoname_staging is not None:
                                            result["tokoname_prediction_staging"] = tokoname_staging
                                            if (
                                                tokoname_staging.get("written") is True
                                                and tokoname_staging.get("engine_invoked_races")
                                            ):
                                                result["prediction_changed"] = True
                                        await apply_heiwajima_live_prediction(target, race_dir, result, logger)
                                        if await apply_karatsu_live_prediction(target, race_dir, result, logger):
                                            result["prediction_changed"] = True
                                        if await apply_kiryu_live_prediction(target, race_dir, result, logger):
                                            result["prediction_changed"] = True
                                        if await apply_naruto_live_prediction(target, race_dir, result, logger):
                                            result["prediction_changed"] = True
                                        await apply_ashiya_live_data(target, race_dir, result, logger)
                                        await apply_toda_live_prediction(target, race_dir, result, logger)
                                        await apply_wakamatsu_live_prediction(target, result, logger, race_dir)
                                        await apply_biwako_live_prediction(target, race_dir, result, logger)
                                        await apply_fukuoka_live_prediction(target, race_dir, result, logger)
                                        await apply_omura_live_prediction(target, race_dir, result, logger)
                                        await apply_omura_live_odds(target, race_dir, logger)
                                        await apply_shimonoseki_live_prediction(target, race_dir, result, logger)
                                    # The prediction lock above must be released before
                                    # invoking the publisher, which acquires that lock.
                                    if (
                                        config.get("priority_immediate_publish") is True
                                        and target_root == resolve_root(config, "live_output_root")
                                        and completed_original_exhibition_changed(result)
                                    ):
                                        result["original_exhibition_immediate_publish"] = (
                                            await publish_priority_display_data(logger, [venue])
                                        )
                        finally:
                            await context.close()

            configured_priority_venues = config.get("priority_venues")
            if configured_priority_venues is None:
                configured_priority_venues = [config.get("priority_venue")]
            priority_venues = {
                str(venue).strip()
                for venue in configured_priority_venues
                if str(venue or "").strip()
            }
            venue_batches = venue_batches_by_priority(by_venue, priority_venues)
            await asyncio.wait_for(
                asyncio.gather(*(run_venue(items) for items in venue_batches)),
                timeout=config["process_timeout_seconds"],
            )
        finally:
            await browser.close()
    response = {
        "status": "completed",
        "changed": any(result["changed"] for result in results),
        "targets": [{"venue": item["venue"], "race_no": item["race_no"]} for item in targets],
        "results": results,
    }
    tokoname_staging = [
        result["tokoname_prediction_staging"]
        for result in results
        if "tokoname_prediction_staging" in result
    ]
    if tokoname_staging:
        response["tokoname_prediction_staging"] = tokoname_staging
    changed_venues = changed_live_venues(results)
    if (
        config.get("priority_immediate_publish") is True
        and target_root == resolve_root(config, "live_output_root")
        and changed_venues
    ):
        response["priority_immediate_publish"] = await publish_priority_display_data(
            logger,
            changed_venues,
        )
    return response


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--now", help="test-only ISO timestamp")
    args = parser.parse_args()
    config = load_config(args.config)
    logger = configure_logging(config)
    current = datetime.fromisoformat(args.now) if args.now else None
    lock_path = resolve_root(config, "lock_path")
    with process_lock(lock_path) as acquired:
        if not acquired:
            logger.info("previous process still running", extra={"event": "process_lock_skip"})
            return 0
        result = asyncio.run(run_once(config, current, args.manifest, args.output_root, args.dry_run))
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result["status"] != "completed" or not any(item.get("error") for item in result.get("results", [])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
