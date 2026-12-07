"""Omura-only 20% probability-mass fusion for the 120 trifecta orders."""

from __future__ import annotations

import itertools
import math
from copy import deepcopy
from typing import Any


MODEL_VERSION = "omura_attack_probability_fusion_v1_20261207"
FUSION_RATE = 0.20


def _number(value: Any) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non_finite_probability")
    return number


def _probability_map(prediction: dict[str, Any], key: str) -> dict[int, float]:
    source = prediction.get(key)
    if not isinstance(source, dict):
        source = (prediction.get("probabilities") or {}).get(key)
    if not isinstance(source, dict):
        raise ValueError(f"missing_{key}_probabilities")
    values = {lane: _number(source.get(str(lane), source.get(lane))) for lane in range(1, 7)}
    if any(value < 0.0 for value in values.values()) or sum(values.values()) <= 0.0:
        raise ValueError(f"invalid_{key}_probabilities")
    return values


def _attack_targets(attack: dict[str, Any] | None) -> dict[str, float]:
    if not isinstance(attack, dict):
        raise ValueError("missing_omura_attack")
    if attack.get("status") != "complete":
        raise ValueError("incomplete_omura_attack")
    head = _number(attack.get("headFlyProbability")) / 100.0
    complete = _number(attack.get("completeFlyProbability")) / 100.0
    if not 0.0 <= complete <= head <= 1.0:
        raise ValueError("invalid_omura_attack_probabilities")
    return {"A": 1.0 - head, "B": head - complete, "C": complete}


def _group(order: tuple[int, int, int]) -> str:
    if order[0] == 1:
        return "A"
    if 1 in order:
        return "B"
    return "C"


def _rounded_percent_map(values: dict[int, float]) -> dict[str, float]:
    rounded = {str(lane): round(values[lane] * 100.0, 6) for lane in range(1, 7)}
    residual = round(100.0 - sum(rounded.values()), 6)
    if residual:
        largest = str(max(values, key=values.get))
        rounded[largest] = round(rounded[largest] + residual, 6)
    return rounded


def fuse_omura_prediction(
    prediction: dict[str, Any],
    attack: dict[str, Any] | None,
    *,
    fusion_rate: float = FUSION_RATE,
) -> dict[str, Any]:
    """Return a fused copy, or an unchanged copy when inputs are unavailable.

    No odds, attack-lane boost, ticket replacement rule, or other correction is
    applied.  A prediction carrying this model version is returned unchanged so
    repeated morning/live attachment cannot fuse twice.
    """
    candidate = deepcopy(prediction)
    current = candidate.get("omuraProbabilityFusion") or {}
    if current.get("modelVersion") == MODEL_VERSION and current.get("status") == "applied":
        return candidate
    if fusion_rate != FUSION_RATE:
        raise ValueError("omura_fusion_rate_must_be_20_percent")

    try:
        win = _probability_map(candidate, "win")
        second = _probability_map(candidate, "second")
        third = _probability_map(candidate, "third")
        targets = _attack_targets(attack)

        raw: dict[tuple[int, int, int], float] = {}
        for order in itertools.permutations(range(1, 7), 3):
            raw[order] = win[order[0]] * second[order[1]] * third[order[2]]
        raw_total = sum(raw.values())
        if raw_total <= 0.0:
            raise ValueError("zero_120_order_mass")
        base = {order: value / raw_total for order, value in raw.items()}
        old_group_mass = {
            group: sum(value for order, value in base.items() if _group(order) == group)
            for group in ("A", "B", "C")
        }
        if any(value <= 0.0 for value in old_group_mass.values()):
            raise ValueError("zero_group_mass")
        fused_group_mass = {
            group: (1.0 - fusion_rate) * old_group_mass[group] + fusion_rate * targets[group]
            for group in ("A", "B", "C")
        }
        fused = {
            order: value * fused_group_mass[_group(order)] / old_group_mass[_group(order)]
            for order, value in base.items()
        }
        fused_total = sum(fused.values())
        fused = {order: value / fused_total for order, value in fused.items()}

        marginals = {
            position: {
                lane: sum(value for order, value in fused.items() if order[position] == lane)
                for lane in range(1, 7)
            }
            for position in range(3)
        }
        ordered = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
        normal = ordered[:10]
        fly = [item for item in ordered if item[0][0] != 1][:10]
        if len(normal) != 10 or len(fly) != 10:
            raise ValueError("ticket_count_not_ten")

        def ticket_rows(rows: list[tuple[tuple[int, int, int], float]], role: str) -> list[dict[str, Any]]:
            return [
                {
                    "combo": "-".join(map(str, order)),
                    "role": role,
                    "probability": round(probability * 100.0, 6),
                    "odds": "-",
                }
                for order, probability in rows
            ]

        legacy = {
            key: deepcopy(candidate.get(key))
            for key in ("win", "second", "third", "top3", "ai", "aiUpset", "tickets")
            if key in candidate
        }
        candidate["win"] = _rounded_percent_map(marginals[0])
        candidate["second"] = _rounded_percent_map(marginals[1])
        candidate["third"] = _rounded_percent_map(marginals[2])
        candidate["top3"] = {
            str(lane): round(
                candidate["win"][str(lane)]
                + candidate["second"][str(lane)]
                + candidate["third"][str(lane)],
                6,
            )
            for lane in range(1, 7)
        }
        normal_tickets = ticket_rows(normal, "通常")
        fly_tickets = ticket_rows(fly, "1号艇頭飛び")
        candidate["ai"] = deepcopy(normal_tickets)
        candidate["aiUpset"] = []
        candidate["tickets"] = deepcopy(normal_tickets)
        candidate["flyPrediction"] = {
            "status": "complete",
            "modelVersion": MODEL_VERSION,
            "probability": round((fused_group_mass["B"] + fused_group_mass["C"]) * 100.0, 6),
            "tickets": fly_tickets,
        }
        candidate["legacyProductionPrediction"] = legacy
        candidate["trifectaProbabilities"] = {
            "modelVersion": MODEL_VERSION,
            "sum": 100.0,
            "ordered": [
                {
                    "combo": "-".join(map(str, order)),
                    "probability": probability * 100.0,
                }
                for order, probability in ordered
            ],
        }
        candidate["omuraProbabilityFusion"] = {
            "status": "applied",
            "modelVersion": MODEL_VERSION,
            "fusionRate": fusion_rate,
            "oldGroupMass": {key: value * 100.0 for key, value in old_group_mass.items()},
            "attackGroupMass": {key: value * 100.0 for key, value in targets.items()},
            "fusedGroupMass": {key: value * 100.0 for key, value in fused_group_mass.items()},
            "normalTicketCount": len(normal_tickets),
            "flyTicketCount": len(fly_tickets),
            "oddsUsed": False,
        }
        return candidate
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        candidate["omuraProbabilityFusion"] = {
            "status": "fallback_legacy",
            "modelVersion": MODEL_VERSION,
            "fusionRate": fusion_rate,
            "reason": f"{type(exc).__name__}: {exc}",
        }
        return candidate
