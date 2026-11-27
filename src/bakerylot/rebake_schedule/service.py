from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..pipeline import ROOT, run as run_discount_pipeline
from .analysis import plan_rebake
from .store import RebakeOrderStore, canonical_fingerprint


def _config() -> dict[str, Any]:
    import json
    return json.loads((ROOT / "configs" / "bakery_policy.json").read_text(encoding="utf-8"))


def schedule_from_snapshot(snapshot: dict[str, Any], config: dict[str, Any] | None = None,
                           **overrides) -> dict[str, Any]:
    """Build the rebake plan from the exact page's lots, leftovers and sales."""
    policy = {**(config or _config()), **{k: v for k, v in overrides.items() if v is not None}}
    next_oven_min = policy.get("next_oven_min")
    slots = int(policy.get("oven_slots", policy.get("rebake_slots", policy.get("total_slots", 18))))
    basic_display = policy.get("basic_display", policy.get("basic_facing", 6))
    yield_per_slot = policy.get("pieces_per_slot", policy.get("slot_pieces", 1))
    distance_limit = float(policy.get("distance_limit", 5.0))

    stages = snapshot.get("stages", [])
    clocks = {row["lot"]: row for row in stages[0]["records"] if isinstance(row, dict) and "expiry" in row}
    stocks = {row["lot"]: row for row in stages[1]["records"] if isinstance(row, dict) and "sold" in row}
    forecasts = {row["lot"]: row for row in stages[2]["records"]
                 if isinstance(row, dict) and "sale_low" in row and "lot" in row}

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for lot, clock in sorted(clocks.items()):
        station, sku = clock["station"], clock["sku"]
        key = (station, sku)
        group = groups.setdefault(key, {
            "station": station, "sku": sku, "leftover": 0, "expiring": 0,
            "sold": 0, "baked": 0, "forecast": 0.0, "demand_floor": 0,
            "demand_ceiling": 0, "distance": 0.0, "calibration_samples": None,
            "calibration_radius": 0.0, "variance": 0, "variance_lots": 0,
            "lot_count": 0, "lots": [],
        })
        stock = stocks.get(lot, {})
        forecast = forecasts.get(lot, {})
        sellable = int(stock.get("sellable", 0) or 0)
        expiry = int(clock["expiry"])
        group["lot_count"] += 1
        group["lots"].append(lot)
        group["leftover"] += sellable
        group["sold"] += int(stock.get("sold", 0) or 0)
        group["baked"] += int(stock.get("oven", 0) or 0)
        variance = int(stock.get("variance", 0) or 0)
        group["variance"] += variance
        if variance < 0:
            group["variance_lots"] += 1
        if next_oven_min is not None and expiry <= int(next_oven_min):
            group["expiring"] += sellable
        if forecast:
            group["forecast"] += float(forecast.get("median", 0) or 0)
            group["demand_floor"] += int(forecast.get("sale_low", 0) or 0)
            group["demand_ceiling"] += int(forecast.get("sale_high", 0) or 0)
            group["distance"] = max(group["distance"], float(forecast.get("distance", 0) or 0))
            observed = forecast.get("校准样本", forecast.get("calibration_samples"))
            if observed is not None:
                group["calibration_samples"] = int(observed) if group["calibration_samples"] is None else max(group["calibration_samples"], int(observed))
            group["calibration_radius"] = max(group["calibration_radius"], float(forecast.get("校准半径", forecast.get("calibration_radius", 0)) or 0))

    budget_cents = int(snapshot.get("ranking_scenario", {}).get("budget_cents", policy.get("capacity_yuan", 80)) * 1)
    used_cents = sum(int(row.get("reserved", 0) or 0) for row in snapshot.get("rows", []))
    candidates = []
    for group in groups.values():
        all_variance = group["lot_count"] > 0 and group["variance_lots"] == group["lot_count"]
        candidate = dict(group)
        if group["variance_lots"] and not all_variance:
            # The bad lot is excluded from sellable stock; retain an auditable
            # warning without freezing the valid lots for that counter/SKU.
            candidate["variance"] = 0
            candidate["inventory_warning"] = "部分炉次盘亏待核对"
        elif all_variance:
            candidate["blocked"] = True
            candidate["block_reason"] = "盘亏待核对，不参加补烤裁决"
        candidates.append(candidate)
    plan = plan_rebake(
        candidates,
        shift=policy.get("shift"),
        day=int(policy["day"]),
        next_oven_min=int(next_oven_min) if next_oven_min is not None else None,
        oven_slots=slots,
        basic_display=basic_display,
        pieces_per_slot=yield_per_slot,
        distance_limit=distance_limit,
        require_risk_evidence=bool(policy.get("require_risk_evidence", True)),
        discount_budget_cents=budget_cents,
        discount_used_cents=used_cents,
        per_counter_sku=int(policy.get("per_counter_sku", 18)),
    )
    plan["audit_id"] = snapshot.get("audit_id")
    plan["discount_authorized_units"] = sum(int(row.get("units", 0) or 0) for row in snapshot.get("rows", []))
    plan["discount_rows"] = len(snapshot.get("rows", []))
    return plan


def build_current_schedule(capacity: int | None = None, *, dataset: Path | str | None = None,
                           **options) -> dict[str, Any]:
    snapshot = run_discount_pipeline(capacity, dataset=None if dataset is None else Path(dataset))
    config = _config()
    return schedule_from_snapshot(snapshot, config, **options)


def recompute_budget_and_limits(capacity: int | None = None, **options) -> dict[str, Any]:
    schedule = build_current_schedule(capacity, **options)
    return {
        **schedule["budget"],
        "oven_slots": schedule["oven_slots"],
        "slots_used": schedule["slots_used"],
        "slots_remaining": schedule["slots_remaining"],
        "basic_display": schedule["basic_display"],
    }


def default_store_path() -> Path:
    configured = os.environ.get("BAKERYLOT_REBAKE_STORE") or os.environ.get("BAKERYLOT_STATE_PATH")
    if configured:
        return Path(configured)
    return ROOT / "state" / "rebake_orders.json"


def commit_current_shift(
    capacity: int | None = None,
    *,
    shift: str | None = None,
    store_path: str | Path | None = None,
    dataset: Path | str | None = None,
    **options,
) -> dict[str, Any]:
    config = _config()
    shift_key = str(shift or options.pop("shift", None) or f'{config["day"]}-evening')
    schedule = build_current_schedule(capacity, dataset=dataset, shift=shift_key, **options)
    path = Path(store_path) if store_path is not None else default_store_path()
    store = RebakeOrderStore(path)
    fingerprint = canonical_fingerprint(schedule)
    order, changed = store.commit(
        shift_key, schedule, fingerprint=fingerprint,
        source_fingerprint=schedule.get("audit_id"),
    )
    return {
        "committed": True,
        "changed": changed,
        "created": changed and order.get("revision", 1) == 1,
        "deduplicated": not changed,
        "record_count": len(store.list_orders()),
        "shift_record_count": store.count_for_shift(shift_key),
        "store_path": str(path),
        "order": order,
        "schedule": order["schedule"],
    }


# Verb-oriented aliases used by callers/tests.
submit_shift_schedule = commit_current_shift
run_shift_schedule = commit_current_shift
generate_current_schedule = build_current_schedule
build_rebake_order = build_current_schedule
plan_from_page = build_current_schedule
create_rebake_record = commit_current_shift
create_rebake_order = commit_current_shift
submit_rebake_order = commit_current_shift
