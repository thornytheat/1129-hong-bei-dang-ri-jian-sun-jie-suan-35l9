import json
from pathlib import Path

import pytest

from bakerylot.rebake_schedule import (
    RebakeOrderStore,
    plan_rebake,
    recalculate_schedule,
)


def line(station="北厅", sku="蜂蜜燕麦", **changes):
    base = {
        "station": station, "sku": sku, "leftover": 0, "expiring": 0,
        "demand_floor": 10, "distance": 1, "calibration_samples": 4,
    }
    base.update(changes)
    return base


def test_expiring_leftovers_are_not_creditable():
    plan = plan_rebake([line(leftover=7, expiring=7)], oven_slots=20, basic_display=2)
    row = plan["lines"][0]
    assert row["creditable_leftover"] == 0
    assert row["units"] == 10
    assert row["slots"] == list(range(1, 11))


def test_slot_limit_and_counter_basic_floor():
    candidates = [
        line(station="A", sku="x", demand_floor=100),
        line(station="A", sku="y", demand_floor=100),
        line(station="B", sku="x", demand_floor=100),
        line(station="B", sku="y", demand_floor=100),
    ]
    plan = plan_rebake(candidates, oven_slots=4, basic_display=1)
    assert plan["slots_used"] == 4
    assert plan["slots_remaining"] == 0
    # Fair first pass gives each counter/product one protected basic slot.
    assert [row["basic_slots"] for row in plan["lines"]] == [1, 1, 1, 1]
    assert plan["all_basics_secured"] is True


def test_sellout_gap_priority_after_basics():
    candidates = [
        line(station="A", sku="small", demand_floor=8),
        line(station="B", sku="large", demand_floor=20),
    ]
    plan = plan_rebake(candidates, oven_slots=12, basic_display=2)
    by_sku = {row["sku"]: row for row in plan["lines"]}
    assert by_sku["large"]["basic_units"] == 2
    assert by_sku["large"]["units"] == 10
    assert by_sku["small"]["units"] == 2


def test_distance_and_empty_calibration_only_keep_basic_display():
    candidates = [
        line(sku="far", distance=5.1, demand_floor=99),
        line(sku="empty", calibration_samples=0, demand_floor=99),
    ]
    plan = plan_rebake(candidates, oven_slots=30, basic_display=3)
    for row in plan["lines"]:
        assert row["units"] == 3
        assert row["extra_units"] == 0
        assert row["risk_limited"] is True

    missing = plan_rebake([line(sku="missing", calibration_samples=None)],
                          oven_slots=30, basic_display=3, require_risk_evidence=True)
    assert missing["lines"][0]["units"] == 3
    assert missing["lines"][0]["risk_limited"] is True


def test_manual_change_recalculates_slot_budget_and_keeps_discount_quota_separate():
    plan = plan_rebake(
        [line()], oven_slots=5, basic_display=1,
        discount_budget_cents=8000, discount_used_cents=7850, per_counter_sku=18,
    )
    changed = recalculate_schedule(
        {"lines": [{"units": 7, "slots": [1, 2, 3, 4, 5, 6, 7]}], "oven_slots": 5}
    )
    assert changed["feasible"] is False
    assert changed["slots_remaining"] == 0
    assert plan["budget"]["rebake_consumes_discount_quota"] is False
    assert plan["budget"]["discount_remaining_cents"] == 150


def test_same_shift_commit_is_idempotent(tmp_path: Path):
    store = RebakeOrderStore(tmp_path / "orders.json")
    first, first_changed = store.commit("晚班", {"v": 1}, fingerprint="same")
    second, changed = store.commit("晚班", {"v": 1}, fingerprint="same")
    assert first_changed is True
    assert changed is False
    assert changed is False
    assert first["order_id"] == second["order_id"]
    assert store.count_for_shift("晚班") == 1


def test_failed_commit_leaves_previous_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "orders.json"
    store = RebakeOrderStore(path)
    store.commit("晚班", {"v": 1}, fingerprint="one")
    before = json.loads(path.read_text(encoding="utf-8"))

    def fail_replace(*args, **kwargs):
        raise OSError("interrupted")

    monkeypatch.setattr("bakerylot.rebake_schedule.store.os.replace", fail_replace)
    with pytest.raises(OSError):
        store.commit("晚班", {"v": 2}, fingerprint="two")
    after = json.loads(path.read_text(encoding="utf-8"))
    assert before == after
    assert after["orders"][0]["revision"] == 1
