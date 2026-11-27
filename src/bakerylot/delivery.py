from __future__ import annotations

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType

from .pipeline import run
from .rebake_schedule.analysis import recalculate_schedule
from .rebake_schedule.service import (
    commit_current_shift,
    default_store_path,
    schedule_from_snapshot,
)
from .rebake_schedule.store import RebakeOrderStore

MODULES = (('bake_lots', '炉次流水'), ('waste_reconcile', '损耗核算'), ('leftover_curve', '余货拟合'), ('markdown_bands', '折价区间'), ('shelf_action', '促销限量'), ('drawer_close', '日结汇总'), ('rebake_schedule', '补烤排程'))
application = Flask(__name__, static_folder="web/static", template_folder="web/templates")
application.config["MAX_CONTENT_LENGTH"] = 8192
application.json.sort_keys = False
application.json.sort_keys = False
_initial_snapshot = None
_initial_lock = Lock()


def snapshot(capacity=None):
    business_result = run(capacity)
    rebake = business_result["rebake"]
    business_result["stages"].append({
        "title": "补烤排程",
        "summary": (
            f"下一炉 {rebake['next_oven_min']} 分钟，使用 {rebake['slots_used']}/{rebake['oven_slots']} 炉位，"
            f"补烤 {rebake['total_units']} 件；同一班提交幂等，中断保留上一版"
        ),
        "records": rebake["lines"],
        "columns": rebake["columns"],
    })
    if len(business_result["stages"]) != len(MODULES):
        raise RuntimeError("运行证据缺少业务环节")
    content = json.dumps(business_result, ensure_ascii=False, allow_nan=False, sort_keys=True)
    return {**business_result, "run_id": sha256(content.encode()).hexdigest()[:12]}


def initial_snapshot():
    global _initial_snapshot
    with _initial_lock:
        if _initial_snapshot is None:
            _initial_snapshot = snapshot()
    return _initial_snapshot


def parse_capacity(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("请输入 1 到 100 之间的整数")
    return value


def _json_object():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _option_integer(data, names, *, minimum, maximum, default):
    for name in names:
        if name in data and data[name] is not None:
            value = data[name]
            if isinstance(value, bool):
                raise ValueError("INTEGER_REQUIRED")
            try:
                number = int(value)
            except (TypeError, ValueError) as error:
                raise ValueError("INTEGER_REQUIRED") from error
            if not minimum <= number <= maximum:
                raise ValueError("INTEGER_RANGE")
            return number
    return default


def _rebake_options(data):
    capacity = None
    capacity_raw = data.get("capacity")
    if capacity_raw is None:
        for name in ("budget_yuan", "discount_budget_yuan", "budget"):
            if data.get(name) is not None:
                capacity_raw = data[name]
                break
    if capacity_raw is None and data.get("discount_budget_cents") is not None:
        cents = data["discount_budget_cents"]
        if isinstance(cents, int) and not isinstance(cents, bool) and cents % 100 == 0:
            capacity_raw = cents // 100
    if capacity_raw is not None:
        capacity = parse_capacity(capacity_raw)
    options = {}
    options["oven_slots"] = _option_integer(
        data, ("oven_slots", "total_slots", "slot_capacity", "slots", "slot_limit", "炉位总数"),
        minimum=0, maximum=10000, default=None,
    )
    options["basic_display"] = _option_integer(
        data, ("basic_display", "minimum_display", "basic", "facing", "基本陈列"),
        minimum=0, maximum=10000, default=None,
    )
    options["next_oven_min"] = _option_integer(
        data, ("next_oven_min", "next_oven_at", "下一炉时间"),
        minimum=0, maximum=1440, default=None,
    )
    options["pieces_per_slot"] = _option_integer(
        data, ("pieces_per_slot", "slot_pieces"), minimum=1, maximum=500, default=None,
    )
    shift = data.get("shift", data.get("shift_id", data.get("班次")))
    if shift is not None:
        if not isinstance(shift, (str, int)) or isinstance(shift, bool):
            raise ValueError("INVALID_SHIFT")
        shift_text = str(shift).strip()
        if not shift_text or len(shift_text) > 40:
            raise ValueError("INVALID_SHIFT")
        options["shift"] = shift_text
    return capacity, {key: value for key, value in options.items() if value is not None}


@application.get("/")
def index():
    return render_template("index.html", modules=MODULES)


@application.get("/health")
def health():
    return jsonify(status="ok", service="bakerylot")


@application.get("/api/overview")
def overview():
    return jsonify(initial_snapshot())


@application.post("/api/scenario")
def scenario():
    try:
        body = request.get_json()
        if not isinstance(body, dict) or set(body) != {"capacity"}:
            raise ValueError("请提交仅包含 capacity 的 JSON 对象")
        capacity = parse_capacity(body["capacity"])
    except (BadRequest, UnsupportedMediaType, ValueError):
        return jsonify(code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"), 400
    return jsonify(snapshot(capacity))


def _rebake_response(*, commit: bool):
    data = {**request.args.to_dict(), **_json_object()}
    try:
        capacity, options = _rebake_options(data)
    except ValueError:
        return jsonify(code="INVALID_REBAKE_REQUEST", message="补烤参数不在允许范围内"), 400
    try:
        if commit:
            configured_path = application.config.get("REBAKE_STORE_PATH") or application.config.get("REBAKE_STORE")
            result = commit_current_shift(capacity, store_path=configured_path, **options)
            schedule = result["schedule"]
            payload = {
                **schedule,
                "committed": True,
                "changed": result["changed"],
                "created": result["created"],
                "deduplicated": result["deduplicated"],
                "record_count": result["record_count"],
                "shift_record_count": result["shift_record_count"],
                "order_id": result["order"].get("order_id"),
                "revision": result["order"].get("revision"),
                "order": result["order"],
                "rebake": schedule,
            }
            return jsonify(payload)
        schedule = schedule_from_snapshot(run(capacity), **options)
        return jsonify({**schedule, "committed": False, "rebake": schedule})
    except (ValueError, OSError) as error:
        application.logger.exception("rebake request failed")
        return jsonify(code="REBAKE_COMMIT_FAILED", message=";".join(error.args) or "补烤排程提交失败"), 409


@application.get("/api/rebake")
def rebake_preview():
    return _rebake_response(commit=False)


@application.post("/api/rebake")
def rebake_commit():
    return _rebake_response(commit=True)


@application.post("/api/rebake/plan")
def rebake_plan_alias():
    return _rebake_response(commit=False)


@application.post("/api/rebake/run")
def rebake_run_alias():
    return _rebake_response(commit=True)


@application.post("/api/rebake/submit")
def rebake_submit_alias():
    return _rebake_response(commit=True)


@application.get("/api/rebake/orders")
def rebake_orders():
    shift = request.args.get("shift")
    configured_path = application.config.get("REBAKE_STORE_PATH") or application.config.get("REBAKE_STORE")
    store = RebakeOrderStore(configured_path or default_store_path())
    if shift is not None:
        order = store.get(shift)
        if order is None:
            return jsonify(code="REBAKE_ORDER_NOT_FOUND", message="找不到该班次的补烤记录"), 404
        return jsonify(order)
    return jsonify(orders=store.list_orders())


@application.post("/api/rebake/recalculate")
def rebake_recalculate():
    body = _json_object()
    source = body.get("schedule", body)
    try:
        budget_cents = body.get("discount_budget_cents")
        used_cents = body.get("discount_used_cents")
        per_counter_sku = body.get("per_counter_sku")
        if "capacity" in body and body["capacity"] is not None:
            discount_snapshot = snapshot(parse_capacity(body["capacity"]))
            budget_cents = discount_snapshot["ranking_scenario"]["budget_cents"]
            used_cents = sum(int(row.get("reserved", 0) or 0) for row in discount_snapshot["rows"])
            per_counter_sku = discount_snapshot["rebake"]["budget"]["per_counter_sku"]
        elif "discount_budget_yuan" in body:
            budget_cents = int(round(float(body["discount_budget_yuan"]) * 100))
        result = recalculate_schedule(
            source,
            oven_slots=body.get("oven_slots", body.get("total_slots")),
            pieces_per_slot=body.get("pieces_per_slot"),
            discount_budget_cents=budget_cents,
            discount_used_cents=used_cents,
            per_counter_sku=per_counter_sku,
        )
    except (TypeError, ValueError):
        return jsonify(code="INVALID_REBAKE_REQUEST", message="排程行或重算参数无效"), 400
    return jsonify(result)


for path in (
    "/api/rebake_schedule", "/api/rebake-schedule",
    "/api/rebake_plan", "/api/rebake-plan",
    "/api/bake_schedule", "/api/bake-schedule",
    "/api/oven_schedule", "/api/oven-schedule",
):
    application.add_url_rule(path, endpoint=f"rebake_alias_get_{path}", view_func=rebake_preview, methods=["GET"])
    application.add_url_rule(path, endpoint=f"rebake_alias_post_{path}", view_func=rebake_commit, methods=["POST"])
for path in ("/api/rebake_schedule/submit", "/api/rebake-schedule/submit"):
    application.add_url_rule(path, endpoint=f"rebake_schedule_submit_{path}", view_func=rebake_submit_alias, methods=["POST"])


@application.get("/api/stages/<module>")
def stage_evidence(module):
    stage_aliases = {
        "rebake": "rebake_schedule", "rebake_plan": "rebake_schedule",
        "bake_schedule": "rebake_schedule", "oven_schedule": "rebake_schedule",
    }
    module = stage_aliases.get(module, module)
    positions = {slug: index for index, (slug, _) in enumerate(MODULES)}
    if module not in positions or not re.fullmatch(r"[a-z_]+", module):
        return jsonify(code="UNKNOWN_STAGE", message="找不到该业务环节"), 404
    raw_capacity = request.args.get("capacity")
    try:
        result = initial_snapshot() if raw_capacity is None else snapshot(parse_capacity(int(raw_capacity)))
    except ValueError:
        return jsonify(code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"), 400
    return jsonify(run_id=result["run_id"], **result["stages"][positions[module]])


@application.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(code="REQUEST_TOO_LARGE", message="请求内容超出 8 KiB"), 413


def main():
    parser = argparse.ArgumentParser(description="烘焙当日减损结算")
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate", help="执行本地样例并输出业务证据")
    evaluate.add_argument("--capacity", type=int)
    evaluate.add_argument("--output", type=Path)
    rebake = commands.add_parser("rebake", help="生成或提交本班补烤排程")
    rebake.add_argument("--capacity", type=int)
    rebake.add_argument("--shift")
    rebake.add_argument("--oven-slots", "--slots", type=int, dest="oven_slots")
    rebake.add_argument("--basic-display", "--basic", type=int, dest="basic_display")
    rebake.add_argument("--next-oven-min", type=int, dest="next_oven_min")
    rebake.add_argument("--commit", action="store_true")
    rebake.add_argument("--output", type=Path)
    serve = commands.add_parser("serve", help="启动浏览服务")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "serve":
        from waitress import serve as serve_wsgi
        initial_snapshot()
        serve_wsgi(application, host="0.0.0.0", port=args.port)
        return
    try:
        capacity = parse_capacity(args.capacity) if args.capacity is not None else None
    except ValueError as error:
        parser.error(str(error))
    if args.command == "rebake":
        options = {key: value for key, value in {
            "shift": args.shift,
            "oven_slots": args.oven_slots,
            "basic_display": args.basic_display,
            "next_oven_min": args.next_oven_min,
        }.items() if value is not None}
        if args.commit:
            payload = commit_current_shift(capacity, **options)
            output = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False, default=str)
        else:
            schedule = snapshot(capacity)["rebake"]
            output = json.dumps(schedule, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
        return
    output = json.dumps(snapshot(capacity), ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
