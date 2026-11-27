"""Supplementary oven scheduling for the current bakery shift."""

from .analysis import (
    allocate_slots,
    budget_limits,
    creditable_stock_from_lots,
    plan_rebake,
    recalculate_schedule,
    schedule_rebakes,
)
from .contracts import RebakeSchedule, ScheduleError
from .planner import RebakePlanner
from .service import (
    build_current_schedule,
    build_rebake_order,
    commit_current_shift,
    create_rebake_order,
    create_rebake_record,
    default_store_path,
    generate_current_schedule,
    plan_from_page,
    run_shift_schedule,
    schedule_from_snapshot,
    submit_rebake_order,
    submit_shift_schedule,
)
from .store import (
    RebakeOrderStore,
    atomic_save_json,
    atomic_write_json,
    canonical_fingerprint,
    save_atomic,
    write_json_atomic,
)

__all__ = [
    "allocate_slots", "budget_limits", "plan_rebake", "schedule_rebakes",
    "creditable_stock_from_lots",
    "recalculate_schedule", "RebakeSchedule", "ScheduleError", "RebakePlanner",
    "build_current_schedule", "commit_current_shift", "default_store_path",
    "schedule_from_snapshot", "RebakeOrderStore", "atomic_write_json",
    "canonical_fingerprint", "submit_shift_schedule", "run_shift_schedule",
    "generate_current_schedule", "create_rebake_record", "save_atomic",
    "atomic_save_json", "write_json_atomic", "build_rebake_order",
    "create_rebake_order", "submit_rebake_order", "plan_from_page",
]
