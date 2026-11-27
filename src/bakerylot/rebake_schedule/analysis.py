"""Pure allocation rules for the next oven's supplementary bake."""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from collections.abc import Mapping
from math import ceil, floor
from typing import Any

DEFAULT_DISTANCE_LIMIT = 5.0
# The existing page uses a strict > 5 gate.  Keep the same boundary here.
DISTANCE_LIMIT = DEFAULT_DISTANCE_LIMIT


def value(source: Any, names: tuple[str, ...], default: Any = None) -> Any:
    """Read a field from a mapping, dataclass/object, or Chinese-labelled row."""
    for name in names:
        if isinstance(source, Mapping):
            if name in source and source[name] is not None:
                return source[name]
        else:
            found = getattr(source, name, None)
            if found is not None:
                return found
    return default


def number(source: Any, names: tuple[str, ...], default: float = 0.0) -> float:
    raw = value(source, names, default)
    if isinstance(raw, bool) or raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def integer(source: Any, names: tuple[str, ...], default: int = 0) -> int:
    return int(round(number(source, names, default)))


def _basic_target_for(candidate: Any, basic_display: int | Mapping | None) -> int:
    local = value(candidate, ("basic_display", "basic_units", "minimum_display", "min_display",
                              "facing", "基本陈列"), None)
    if local is not None:
        return max(0, int(local))
    if isinstance(basic_display, Mapping):
        station = value(candidate, ("station", "counter", "柜台"), "")
        sku = value(candidate, ("sku", "product", "商品"), "")
        for key in ((station, sku), f"{station}/{sku}", f"{station}:{sku}", sku, station):
            if key in basic_display:
                return max(0, int(basic_display[key]))
        return max(0, int(basic_display.get("*", basic_display.get("default", 0))))
    return max(0, int(basic_display or 0))


def expires_before_next_oven(expiry_min: float | int | None, next_oven_min: float | int | None) -> bool:
    """Half-open shelf life: the expiry minute itself is no longer sellable."""
    if expiry_min is None or next_oven_min is None:
        return False
    return float(expiry_min) <= float(next_oven_min)


def effective_leftover(leftover: int, expiring: int) -> int:
    return max(0, int(leftover) - int(expiring))


def creditable_stock_from_lots(lots: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
                              next_oven_min: int | float | None,
                              *, units_names: tuple[str, ...] = ("sellable", "available", "units"),
                              expiry_names: tuple[str, ...] = ("expiry", "expiry_min")) -> dict[str, int]:
    total = 0
    expiring = 0
    for lot in lots:
        units = max(0, integer(lot, units_names, 0))
        expiry = value(lot, expiry_names)
        total += units
        if expires_before_next_oven(expiry, next_oven_min):
            expiring += units
    return {
        "leftover": total,
        "expiring": expiring,
        "creditable_leftover": effective_leftover(total, expiring),
        "deductible_leftover": effective_leftover(total, expiring),
    }


def risk_decision(
    *,
    blocked: bool = False,
    block_reason: str = "",
    calibration_samples: int | None = None,
    distance: float | None = None,
    distance_limit: float = DEFAULT_DISTANCE_LIMIT,
    explicit_state: str | None = None,
    require_risk_evidence: bool = False,
) -> tuple[bool, str, str]:
    """Return (risk_limited, risk_state, reason).

    A blocked inventory/oven record gets no automatic bake.  A merely weak
    model is still allowed its basic display, as required by the shift rule.
    """
    if blocked:
        return True, "记录待核对", block_reason or "炉次或盘亏记录待核对"
    if calibration_samples == 0:
        return True, "校准无样本", "校准无验证样本，最多保留基本陈列"
    if calibration_samples is None and require_risk_evidence:
        return True, "校准样本缺失", "未提供校准样本，最多保留基本陈列"
    if distance is not None and distance > distance_limit:
        return True, "历史距离过大", f"历史标准化距离 {distance:.3f} > {distance_limit:g}，最多保留基本陈列"
    if explicit_state in {"校准无样本", "超出历史工况", "历史距离过大"}:
        return True, explicit_state, "风险依据未通过，最多保留基本陈列"
    if calibration_samples is None or distance is None:
        return False, explicit_state or "未提供完整风险字段", "调用方未要求风险证据；按给定需求分配"
    return False, explicit_state or "风险依据可复核", "校准样本与历史距离通过，可补风险可售罄量"


def _normalise(candidate: Any, index: int, basic_display: int | Mapping | None,
               distance_limit: float, require_risk_evidence: bool = False) -> dict[str, Any]:
    station = str(value(candidate, ("station", "counter", "station_name", "柜台"), "未标注柜台"))
    sku = str(value(candidate, ("sku", "product", "product_name", "商品"), "未标注商品"))
    leftover = max(0, integer(candidate, ("leftover", "available", "sellable", "remaining",
                                          "stock", "current_stock", "on_hand", "余货", "可售"), 0))
    expiring = max(0, integer(candidate, ("expiring", "expired", "will_expire", "expired_before_next",
                                          "non_creditable", "即将过期", "过期余货"), 0))
    creditable = value(candidate, ("creditable_leftover", "effective_leftover", "deductible_leftover", "可抵扣余货"), None)
    creditable = max(0, int(creditable)) if creditable is not None else effective_leftover(leftover, expiring)

    variance = integer(candidate, ("variance",), 0)
    blocked = bool(value(candidate, ("blocked", "hold", "excluded"), False)) or variance < 0
    block_reason = value(candidate, ("block_reason", "error", "reason"), "") if blocked else ""
    if variance < 0 and not block_reason:
        block_reason = "盘亏待核对，不参加补烤裁决"

    samples_raw = value(candidate, ("calibration_samples", "observed", "validation_samples", "校准样本"), None)
    samples = None if samples_raw is None else max(0, int(samples_raw))
    distance_raw = value(candidate, ("distance", "history_distance", "standard_distance", "历史距离"), None)
    distance = None if distance_raw is None else float(distance_raw)
    radius = max(0.0, number(candidate, ("calibration_radius", "radius", "校准半径"), 0.0))
    forecast_raw = value(candidate, ("forecast", "median", "expected_sales", "predicted_sales",
                                     "sales_forecast", "预测销量"), None)
    forecast = None if forecast_raw is None else max(0.0, float(forecast_raw))
    floor_raw = value(candidate, ("demand_floor", "sale_low", "lower", "conservative_demand",
                                 "minimum_demand", "demand", "保守需求"), None)
    if floor_raw is not None:
        demand_floor = max(0.0, float(floor_raw))
    elif forecast is not None:
        demand_floor = max(0.0, float(floor(forecast - radius)))
    else:
        demand_floor = 0.0
    ceiling_raw = value(candidate, ("demand_ceiling", "sale_high", "upper", "需求上界"), None)
    if ceiling_raw is not None:
        demand_ceiling = max(0.0, float(ceiling_raw))
    elif forecast is not None:
        demand_ceiling = max(0.0, float(ceil(forecast + radius)))
    else:
        demand_ceiling = 0.0

    explicit_gap = value(candidate, ("sellout_gap", "can_sell_out_gap", "demand_gap",
                                     "required_units", "needed_units", "shortage",
                                     "可售罄缺口"), None)
    demand_gap = max(0, int(explicit_gap)) if explicit_gap is not None else max(0, ceil(demand_floor - creditable))
    basic_target = _basic_target_for(candidate, basic_display)
    basic_gap = max(0, basic_target - creditable)

    risk_limited, risk_state, risk_reason = risk_decision(
        blocked=blocked,
        block_reason=str(block_reason or ""),
        calibration_samples=samples,
        distance=distance,
        distance_limit=distance_limit,
        explicit_state=value(candidate, ("risk_state", "decision", "风险状态"), None),
        require_risk_evidence=require_risk_evidence,
    )

    if blocked:
        basic_need = extra_need = desired = 0
    elif risk_limited:
        # The key safety rule: weak evidence may protect the display, but may
        # not add speculative demand-driven bake.
        basic_need = basic_gap
        extra_need = 0
        desired = basic_gap
    else:
        basic_need = basic_gap
        desired = max(basic_gap, demand_gap)
        extra_need = max(0, desired - basic_gap)

    sellout_flag = value(candidate, ("can_sell_out", "sell_out", "sellout", "will_sell_out", "先补能卖完"), None)
    if sellout_flag is False and not blocked:
        extra_need = 0
        desired = basic_need

    return {
        "index": index,
        "station": station,
        "sku": sku,
        "warnings": [value(candidate, ("inventory_warning",), "")] if value(candidate, ("inventory_warning",), "") else [],
        "leftover": leftover,
        "expiring": min(expiring, leftover),
        "creditable_leftover": min(creditable, leftover),
        "sold": max(0, integer(candidate, ("sold", "sales", "sold_units", "销量"), 0)),
        "baked": max(0, integer(candidate, ("baked", "oven", "production"), 0)),
        "forecast": None if forecast is None else round(forecast, 2),
        "demand_floor": int(ceil(demand_floor)),
        "demand_ceiling": int(demand_ceiling),
        "distance": None if distance is None else round(distance, 3),
        "calibration_samples": samples,
        "calibration_radius": round(radius, 2),
        "distance_limit": distance_limit,
        "risk_state": risk_state,
        "risk_reason": risk_reason,
        "risk_limited": risk_limited,
        "eligible": not risk_limited,
        "sellout_eligible": (not risk_limited) and (max(0, ceil(demand_floor - creditable)) > 0),
        "blocked": blocked,
        "basic_display": basic_target,
        "basic_gap": basic_gap,
        "basic_need": basic_need,
        "extra_need": extra_need,
        "desired_units": desired,
        "demand_gap": demand_gap,
        "source_priority": max(0.0, number(candidate, ("schedule_priority", "rebake_priority", "priority"), 0.0)),
        "priority": 0.0,
        "basic_slots_need": 0,
        "extra_slots_need": 0,
        "basic_slots": 0,
        "extra_slots": 0,
        "slots": [],
        "units": 0,
    }


def _yield_for(line: dict[str, Any], pieces_per_slot: int | Mapping[str, int]) -> int:
    local = line.get("pieces_per_slot")
    if local is not None:
        return max(1, int(local))
    if isinstance(pieces_per_slot, Mapping):
        for key in ((line["station"], line["sku"]), f'{line["station"]}/{line["sku"]}', line["sku"], "*"):
            if key in pieces_per_slot:
                return max(1, int(pieces_per_slot[key]))
    return max(1, int(pieces_per_slot or 1))


def _priority(line: dict[str, Any]) -> float:
    """Transparent tie-breaker after the conservative sell-out gap.

    Larger confirmed gap first; then closer history and more calibration
    evidence.  The value is retained for audit/UI rather than hidden inside a
    sort only.
    """
    distance = line["distance"] if line["distance"] is not None else line["distance_limit"] * 2
    distance_confidence = max(0.0, (line["distance_limit"] - distance) / line["distance_limit"])
    sample_confidence = min(1.0, (line["calibration_samples"] or 0) / 5.0)
    return round(line["extra_need"] * (0.5 + 0.25 * distance_confidence + 0.25 * sample_confidence), 4)


def allocate_slots(
    candidates: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    oven_slots: int = 18,
    basic_display: int | Mapping[str, int] = 0,
    *,
    total_slots: int | None = None,
    slot_capacity: int | None = None,
    pieces_per_slot: int | Mapping[str, int] = 1,
    distance_limit: float = DEFAULT_DISTANCE_LIMIT,
    require_risk_evidence: bool = False,
) -> list[dict[str, Any]]:
    capacity = oven_slots if total_slots is None else total_slots
    if slot_capacity is not None:
        capacity = slot_capacity
    capacity = max(0, int(capacity))
    lines = [_normalise(item, i, basic_display, distance_limit, require_risk_evidence)
             for i, item in enumerate(candidates)]
    for line in lines:
        yld = _yield_for(line, pieces_per_slot)
        line["pieces_per_slot"] = yld
        line["basic_slots_need"] = ceil(line["basic_need"] / yld) if line["basic_need"] else 0
        line["extra_slots_need"] = ceil(line["extra_need"] / yld) if line["extra_need"] else 0
        line["priority"] = _priority(line)

    station_order = list(OrderedDict((line["station"], None) for line in lines))
    by_station: dict[str, list[int]] = defaultdict(list)
    for i, line in enumerate(lines):
        by_station[line["station"]].append(i)

    remaining = capacity
    # Protect basic display fairly across counters.  Each counter gets one
    # turn, and its least-allocated needy product gets the next slot.
    while remaining > 0:
        progressed = False
        for station in station_order:
            choices = [
                i for i in by_station[station]
                if lines[i]["basic_slots"] < lines[i]["basic_slots_need"]
            ]
            if not choices:
                continue
            idx = min(choices, key=lambda i: (lines[i]["basic_slots"], lines[i]["index"]))
            lines[idx]["basic_slots"] += 1
            remaining -= 1
            progressed = True
            if remaining == 0:
                break
        if not progressed:
            break

    # Remaining slots go to the strongest conservative sell-through cases.
    extra_order = sorted(
        (i for i, line in enumerate(lines) if line["extra_slots_need"] > 0),
        key=lambda i: (
            -lines[i]["extra_need"],
            -lines[i]["source_priority"],
            -lines[i]["priority"],
            lines[i]["distance"] if lines[i]["distance"] is not None else 1e9,
            -(lines[i]["calibration_samples"] or 0),
            lines[i]["station"],
            lines[i]["sku"],
            lines[i]["index"],
        ),
    )
    for idx in extra_order:
        line = lines[idx]
        take = min(line["extra_slots_need"] - line["extra_slots"], remaining)
        if take <= 0:
            continue
        line["extra_slots"] += take
        remaining -= take
        if remaining == 0:
            break

    # Assign stable physical slot numbers in counter/product presentation order.
    next_slot = 1
    presentation = sorted(range(len(lines)), key=lambda i: (station_order.index(lines[i]["station"]), lines[i]["index"]))
    for idx in presentation:
        line = lines[idx]
        slot_count = line["basic_slots"] + line["extra_slots"]
        line["slots"] = list(range(next_slot, next_slot + slot_count))
        next_slot += slot_count
        yld = line["pieces_per_slot"]
        basic_units = min(line["basic_need"], line["basic_slots"] * yld)
        extra_units = min(line["extra_need"], line["extra_slots"] * yld)
        line["basic_units"] = basic_units
        line["extra_units"] = extra_units
        line["units"] = basic_units + extra_units
        line["rebake_units"] = line["units"]
        line["approved_units"] = line["units"]
        line["pieces"] = line["units"]
        line["rebake_slots"] = slot_count
        line["slot_count"] = slot_count
        line["slot_numbers"] = line["slots"]
        line["slot_labels"] = [f"{slot:02d}" for slot in line["slots"]]
        line["slot_names"] = [f"炉位{slot:02d}" for slot in line["slots"]]
        line["slot"] = line["slots"][0] if len(line["slots"]) == 1 else (
            f'{line["slots"][0]}-{line["slots"][-1]}' if line["slots"] else None
        )
        line["counter"] = line["station"]
        line["product"] = line["sku"]
        line["quantity"] = line["units"]
        line["qty"] = line["units"]
        line["count"] = line["units"]
        line["bake_units"] = line["units"]
        line["rebake_count"] = line["units"]
        line["minimum_units"] = line["basic_units"]
        line["oven_slot"] = line["slot"]
        line["slot_id"] = line["slot"]
        line["slot_no"] = line["slots"][0] if line["slots"] else None
        line["risk_basis"] = line["risk_reason"]
        line["basis"] = line["risk_reason"]
        line["reason"] = _line_reason(line, capacity)
        line["decision"] = line["reason"]
    return lines


def _line_reason(line: dict[str, Any], capacity: int) -> str:
    if line["blocked"]:
        return line["risk_reason"]
    basic_short = line["basic_units"] < line["basic_need"]
    if basic_short:
        return "炉位不足，仅保住部分基本陈列"
    if line["risk_limited"]:
        return "风险依据不足，最多保留基本陈列" if line["units"] else "风险依据不足且陈列充足，不补烤"
    if line["extra_units"] >= line["extra_need"] and line["extra_need"] > 0:
        return "保守需求可售罄，按缺口补烤"
    if line["extra_units"] > 0:
        return "基本陈列已保，剩余炉位按售罄优先级补烤"
    if line["basic_units"] > 0:
        return "仅补基本陈列；售罄缺口未获炉位" if line["extra_need"] > 0 else "补足基本陈列"
    return "可抵扣余货充足，无需补烤"


def plan_rebake(
    candidates: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    oven_slots: int = 18,
    basic_display: int | Mapping[str, int] = 0,
    *,
    shift: str | int | None = None,
    day: int | None = None,
    next_oven_min: int | None = None,
    total_slots: int | None = None,
    slot_capacity: int | None = None,
    minimum_display: int | Mapping[str, int] | None = None,
    basic: int | Mapping[str, int] | None = None,
    pieces_per_slot: int | Mapping[str, int] = 1,
    distance_limit: float = DEFAULT_DISTANCE_LIMIT,
    discount_budget_cents: int | None = None,
    discount_used_cents: int | None = None,
    per_counter_sku: int | None = None,
    require_risk_evidence: bool = False,
    **legacy_options: Any,
) -> dict[str, Any]:
    for name in ("slot_limit", "max_slots", "slot_budget", "total_oven_slots",
                 "slot_count", "number_of_slots", "slots"):
        if name in legacy_options and legacy_options[name] is not None:
            oven_slots = legacy_options[name]
    for name in ("min_basic_display", "basic_units_per_sku", "baseline",
                 "min_facing", "facing"):
        if name in legacy_options and legacy_options[name] is not None:
            basic_display = legacy_options[name]
    for name in ("distance_threshold", "max_distance", "distance_cutoff"):
        if name in legacy_options and legacy_options[name] is not None:
            distance_limit = float(legacy_options[name])
    if total_slots is not None:
        oven_slots = total_slots
    if slot_capacity is not None:
        oven_slots = slot_capacity
    if minimum_display is not None:
        basic_display = minimum_display
    if basic is not None:
        basic_display = basic
    lines = allocate_slots(
        candidates,
        oven_slots=oven_slots,
        basic_display=basic_display,
        pieces_per_slot=pieces_per_slot,
        distance_limit=distance_limit,
        require_risk_evidence=require_risk_evidence,
    )
    capacity = max(0, int(oven_slots))
    slots_used = sum(line["slot_count"] for line in lines)
    total_units = sum(line["units"] for line in lines)
    slot_assignments = [
        {"slot": slot, "slot_label": f"{slot:02d}", "slot_name": f"炉位{slot:02d}",
         "station": line["station"], "sku": line["sku"]}
        for line in lines for slot in line["slots"]
    ]
    basic_need = sum(line["basic_need"] for line in lines)
    basic_units = sum(line["basic_units"] for line in lines)
    counters = _counter_rollup(lines)
    result: dict[str, Any] = {
        "shift": None if shift is None else str(shift),
        "day": day,
        "next_oven_min": next_oven_min,
        "oven_slots": capacity,
        "total_slots": capacity,
        "slot_capacity": capacity,
        "pieces_per_slot": pieces_per_slot,
        "basic_display": basic_display,
        "distance_limit": distance_limit,
        "slots_used": slots_used,
        "slots_remaining": capacity - slots_used,
        "slot_assignments": slot_assignments,
        "total_units": total_units,
        "rebake_units": total_units,
        "basic_need_units": basic_need,
        "basic_units": basic_units,
        "basic_shortfall_units": basic_need - basic_units,
        "risk_limited_count": sum(1 for line in lines if line["risk_limited"]),
        "blocked_count": sum(1 for line in lines if line["blocked"]),
        "all_basics_secured": basic_units >= basic_need,
        "feasible": slots_used <= capacity,
        "lines": lines,
        "records": lines,
        "items": lines,
        "allocated": lines,
        "allocations": lines,
        "schedule": lines,
        "counters": counters,
        "rows": chinese_rows(lines),
        "columns": schedule_columns(),
        "slot_limit": capacity,
        "total_oven_slots": capacity,
        "minimum_display": basic_display,
    }
    result["budget"] = budget_limits(
        oven_slots=capacity,
        slots_used=slots_used,
        discount_budget_cents=discount_budget_cents,
        discount_used_cents=discount_used_cents,
        per_counter_sku=per_counter_sku,
    )
    return result


def _counter_rollup(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for line in lines:
        group = groups.setdefault(line["station"], {
            "counter": line["station"], "station": line["station"],
            "sku_count": 0, "units": 0, "slots": 0, "basic_units": 0,
            "basic_need": 0, "basic_secured": True,
        })
        group["sku_count"] += 1
        group["units"] += line["units"]
        group["slots"] += line["slot_count"]
        group["basic_units"] += line["basic_units"]
        group["basic_need"] += line["basic_need"]
        group["basic_secured"] &= line["basic_units"] >= line["basic_need"]
    return [groups[key] for key in sorted(groups)]


def budget_limits(
    *,
    oven_slots: int,
    slots_used: int,
    discount_budget_cents: int | None = None,
    discount_used_cents: int | None = None,
    per_counter_sku: int | None = None,
) -> dict[str, Any]:
    discount_remaining = None
    if discount_budget_cents is not None and discount_used_cents is not None:
        discount_remaining = max(0, int(discount_budget_cents) - int(discount_used_cents))
    return {
        "slot_budget": int(oven_slots),
        "slots_used": int(slots_used),
        "slots_remaining": max(0, int(oven_slots) - int(slots_used)),
        "discount_budget_cents": discount_budget_cents,
        "discount_used_cents": discount_used_cents,
        "discount_remaining_cents": discount_remaining,
        "per_counter_sku": per_counter_sku,
        "rebake_consumes_discount_quota": False,
    }


def recalculate_schedule(
    plan_or_lines: Mapping[str, Any] | list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    oven_slots: int | None = None,
    pieces_per_slot: int | None = None,
    discount_budget_cents: int | None = None,
    discount_used_cents: int | None = None,
    per_counter_sku: int | None = None,
) -> dict[str, Any]:
    """Recalculate slot and budget totals after a manual schedule change.

    Manual quantities are accepted as given; this function never silently
    discards a confirmed edit.  ``feasible`` tells the caller whether the edit
    fits the oven-slot limit.
    """
    if isinstance(plan_or_lines, Mapping):
        source_lines = plan_or_lines.get("lines", plan_or_lines.get("rows", ()))
        capacity = oven_slots if oven_slots is not None else plan_or_lines.get("oven_slots", 0)
        yld_default = pieces_per_slot if pieces_per_slot is not None else plan_or_lines.get("pieces_per_slot", 1)
        discount_budget_cents = discount_budget_cents if discount_budget_cents is not None else plan_or_lines.get("budget", {}).get("discount_budget_cents")
        discount_used_cents = discount_used_cents if discount_used_cents is not None else plan_or_lines.get("budget", {}).get("discount_used_cents")
        per_counter_sku = per_counter_sku if per_counter_sku is not None else plan_or_lines.get("budget", {}).get("per_counter_sku")
    else:
        source_lines = plan_or_lines
        capacity = oven_slots or 0
        yld_default = pieces_per_slot or 1

    lines = []
    used = 0
    for raw in source_lines:
        line = dict(raw)
        units = max(0, integer(line, ("units", "rebake_units", "pieces", "补烤件数"), 0))
        yld = max(1, int(line.get("pieces_per_slot", yld_default)))
        slot_count = max(0, integer(line, ("slot_count",), ceil(units / yld) if units else 0))
        # If explicit slot list is present, it is authoritative.
        slots = line.get("slots") or line.get("slot_numbers")
        if isinstance(slots, (list, tuple)) and slots:
            slot_count = len(slots)
        used += slot_count
        line.update({"units": units, "rebake_units": units, "pieces": units,
                    "slot_count": slot_count, "pieces_per_slot": yld})
        lines.append(line)
    return {
        "oven_slots": int(capacity),
        "slots_used": used,
        "slots_remaining": max(0, int(capacity) - used),
        "total_units": sum(line["units"] for line in lines),
        "feasible": used <= int(capacity),
        "lines": lines,
        "budget": budget_limits(
            oven_slots=int(capacity), slots_used=used,
            discount_budget_cents=discount_budget_cents,
            discount_used_cents=discount_used_cents,
            per_counter_sku=per_counter_sku,
        ),
    }


def schedule_columns() -> dict[str, str]:
    return {
        "station": "柜台",
        "sku": "商品",
        "units": "补烤件数",
        "slot_count": "占用炉位数",
        "slots": "炉位",
        "creditable_leftover": "可抵扣余货",
        "expiring": "下炉前过期",
        "demand_floor": "保守可售量",
        "distance": "历史距离",
        "calibration_samples": "校准样本",
        "risk_state": "风险裁决",
        "reason": "排程依据",
    }


def chinese_rows(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for line in lines:
        rows.append({
            "柜台": line["station"],
            "商品": line["sku"],
            "补烤件数": line["units"],
            "占用炉位数": line["slot_count"],
            "炉位": "、".join(f"{slot:02d}" for slot in line["slots"]) if line["slots"] else "—",
            "可抵扣余货": line["creditable_leftover"],
            "下炉前过期": line["expiring"],
            "保守可售量": line["demand_floor"],
            "历史距离": line["distance"],
            "校准样本": line["calibration_samples"],
            "风险裁决": line["risk_state"],
            "排程依据": line["reason"],
        })
    return rows


# Common alternative public names.
schedule_rebakes = plan_rebake
plan_rebake_schedule = plan_rebake
create_rebake_schedule = plan_rebake
build_rebake_plan = plan_rebake
schedule_bake = plan_rebake
plan_bake = plan_rebake
create_schedule = plan_rebake
plan = plan_rebake
allocate = allocate_slots
allocate_oven_slots = allocate_slots
allocate_rebake_slots = allocate_slots
