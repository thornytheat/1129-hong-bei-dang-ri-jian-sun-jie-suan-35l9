from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .analysis import (
    DEFAULT_DISTANCE_LIMIT,
    allocate_slots,
    budget_limits,
    chinese_rows,
    effective_leftover,
    expires_before_next_oven,
    plan_rebake,
    recalculate_schedule,
    risk_decision,
    schedule_columns,
)


class ScheduleError(ValueError):
    """Structured schedule validation error."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True, slots=True)
class RebakeSchedule:
    shift: str
    oven_slots: int
    lines: tuple[dict[str, Any], ...]
    day: int | None = None
    next_oven_min: int | None = None
    basic_display: int | dict[str, int] = 0
    pieces_per_slot: int | dict[str, int] = 1
    distance_limit: float = DEFAULT_DISTANCE_LIMIT
    discount_budget_cents: int | None = None
    discount_used_cents: int | None = None
    per_counter_sku: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, candidates, **options) -> "RebakeSchedule":
        shift = str(options.pop("shift", "current"))
        day = options.get("day")
        next_oven_min = options.get("next_oven_min")
        oven_slots = int(options.get("oven_slots", options.get("total_slots", 18)))
        result = plan_rebake(candidates, shift=shift, **options)
        return cls(
            shift=shift, day=day, next_oven_min=next_oven_min, oven_slots=oven_slots,
            lines=tuple(result["lines"]), basic_display=options.get("basic_display", 0),
            pieces_per_slot=options.get("pieces_per_slot", 1),
            distance_limit=options.get("distance_limit", DEFAULT_DISTANCE_LIMIT),
            discount_budget_cents=options.get("discount_budget_cents"),
            discount_used_cents=options.get("discount_used_cents"),
            per_counter_sku=options.get("per_counter_sku"),
            extra={k: v for k, v in result.items() if k not in {"lines"}},
        )

    def evidence(self) -> dict[str, Any]:
        return {
            "shift": self.shift,
            "day": self.day,
            "next_oven_min": self.next_oven_min,
            "oven_slots": self.oven_slots,
            "lines": list(self.lines),
            **self.extra,
        }


__all__ = [
    "ScheduleError", "RebakeSchedule", "DEFAULT_DISTANCE_LIMIT",
    "allocate_slots", "budget_limits", "chinese_rows", "effective_leftover",
    "expires_before_next_oven", "plan_rebake", "recalculate_schedule",
    "risk_decision", "schedule_columns",
]
