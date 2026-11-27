from .analysis import *  # noqa: F401,F403
from .analysis import (
    allocate_oven_slots,
    allocate_rebake_slots,
    plan,
    plan_rebake,
    plan_rebake_schedule,
    schedule_rebakes,
)


class RebakePlanner:
    """Small object wrapper for callers that prefer a configured planner."""

    def __init__(self, *, oven_slots=18, basic_display=0, pieces_per_slot=1,
                 distance_limit=5.0, **defaults):
        self.defaults = {
            "oven_slots": oven_slots,
            "basic_display": basic_display,
            "pieces_per_slot": pieces_per_slot,
            "distance_limit": distance_limit,
            **defaults,
        }

    def plan(self, candidates, **overrides):
        options = {**self.defaults, **overrides}
        return plan_rebake(candidates, **options)

    allocate = plan
    create = plan
