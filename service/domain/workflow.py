"""Operate the material-substitution catalog, quoting and reservation workflows."""
import json

from . import catalog, combination, orders, requirements, waivers


def configure(db):
    catalog.configure(db)
    requirements.configure(db)
    orders.configure(db)
    waivers.configure(db)


def review_inventory(db, data):
    requested = data.get("category")
    household = catalog.category(requested) if requested is not None else None
    active = data.get("active_only", True)
    if type(active) is not bool:
        raise ValueError("active_only must be boolean")
    return {"offers": list(catalog.offers(db, household, active))}


def insight(db, data):
    profile = requirements.read(db, data)
    line_name = catalog.key(data.get("line"), "line")
    line = next((item for item in profile["lines"] if item["line"] == line_name), None)
    if line is None:
        raise ValueError("Unknown request line")
    requested_offer = data.get("offer")
    if requested_offer is not None:
        requested_offer = catalog.key(requested_offer, "offer")
    results = []
    for row in catalog.offers(db, active_only=False):
        if requested_offer is not None and row["offer"] != requested_offer:
            continue
        results.append(requirements.explain(line, row, profile))
    return {"request": profile["request"], "version": profile["version"], "line": line_name, "offers": results}


def recommend(db, data):
    profile = requirements.read(db, data)
    number = catalog.int_range(data.get("limit", 3), "limit", 1, 8)
    waiver = None
    search_profile = profile
    if data.get("waiver") is not None:
        # Re-plan under exactly one valid slip; slips are never combined.
        waiver = waivers.require_usable(db, catalog.key(data.get("waiver"), "waiver"), profile["request"])
        search_profile = waivers.relaxed_profile(profile, json.loads(waiver["relaxed"]), waiver["cap_cents"])
    inventory = {row["offer"]: row for row in catalog.offers(db)}
    alternatives, explanations = combination.packages(search_profile, inventory, number)
    quoted = []
    for package in alternatives:
        if waiver is not None:
            package["waiver"] = waiver["waiver"]
            package["top_up_cents"] = max(0, package["total_cents"] - profile["budget_cents"])
        quoted.append(orders.quote(db, profile, package))
    return {"request": profile["request"], "version": profile["version"],
            "status": "quoted" if quoted else "no-package",
            "packages": quoted, **explanations}


def plan_rank(plan):
    items = tuple((line, field) for line, fields in plan["relaxed"].items() for field in fields)
    return (plan["top_up_cents"], len(items), plan["total_cents"], items, plan.get("waiver") or "")


def cheapest_plan(profile, relaxed, cap_cents, inventory):
    budget = profile["budget_cents"]
    found, _ = combination.packages(waivers.relaxed_profile(profile, relaxed, cap_cents),
                                    inventory, 1, key=combination.cost_key)
    if not found:
        return None
    package = found[0]
    return {"relaxed": relaxed, "total_cents": package["total_cents"],
            "top_up_cents": max(0, package["total_cents"] - budget)}


def best_relaxation(profile, relaxed, cap_cents, inventory):
    pool = [(line, field) for line, fields in relaxed.items() for field in fields]
    best = None
    for mask in range(1 << len(pool)):
        subset = {}
        for index, (line, field) in enumerate(pool):
            if mask & (1 << index):
                subset.setdefault(line, []).append(field)
        plan = cheapest_plan(profile, subset, cap_cents, inventory)
        if plan is not None and (best is None or plan_rank(plan) < plan_rank(best)):
            best = plan
    return best


def recommend_relaxation(db, data):
    profile = requirements.read(db, data)
    if data.get("waiver") is not None:
        slips = [waivers.require_usable(db, catalog.key(data.get("waiver"), "waiver"), profile["request"])]
    else:
        slips = waivers.active_for_request(db, profile["request"])
    inventory = {row["offer"]: row for row in catalog.offers(db)}
    budget = profile["budget_cents"]
    plans = []
    baseline = cheapest_plan(profile, {}, 0, inventory)
    if baseline is not None:
        plans.append({"waiver": None, "cap_cents": 0, **baseline})
    considered = []
    for slip in slips:
        relaxed = json.loads(slip["relaxed"])
        plan = best_relaxation(profile, relaxed, slip["cap_cents"], inventory)
        if plan is None:
            considered.append({"waiver": slip["waiver"], "cap_cents": slip["cap_cents"], "feasible": False})
            continue
        considered.append({"waiver": slip["waiver"], "cap_cents": slip["cap_cents"], "feasible": True,
                           "relaxed": plan["relaxed"], "top_up_cents": plan["top_up_cents"],
                           "total_cents": plan["total_cents"]})
        plans.append({"waiver": slip["waiver"], "cap_cents": slip["cap_cents"], **plan})
    result = {"request": profile["request"], "version": profile["version"], "considered": considered}
    if not plans:
        return {**result, "status": "no-package"}
    choice = min(plans, key=plan_rank)
    recommendation = {"waiver": choice["waiver"], "relaxed": choice["relaxed"],
                      "top_up_cents": choice["top_up_cents"], "total_cents": choice["total_cents"],
                      "budget_cents": budget, "cap_cents": choice["cap_cents"]}
    return {**result, "status": "recommended", "recommendation": recommendation}


def quote_status(db, data):
    signature = orders.quote_id(data.get("quote"))
    quote_record = orders.get_quote(db, signature)
    try:
        inventory = orders.validate(db, quote_record)
    except ValueError as exc:
        return {"quote": signature, "state": "stale", "reason": str(exc)}
    return {"quote": signature, "state": "valid", "required_packs": dict(inventory),
            "total_cents": quote_record["package"]["total_cents"]}


def confirm(db, data):
    return orders.transition(db, data, "confirmed")


def cancel(db, data):
    return orders.transition(db, data, "cancelled")


def summary(db, data):
    request = requirements.read(db, data)
    stats = {"reserved": 0, "confirmed": 0, "cancelled": 0}
    rows = db.execute("""
        SELECT o.state, COUNT(*) AS number FROM art_quotes q JOIN art_orders o USING(quote)
        WHERE q.request=? GROUP BY o.state
    """, (request["request"],))
    for row in rows:
        stats[row["state"]] = row["number"]
    total = db.execute("SELECT COUNT(*) FROM art_quotes WHERE request=? AND revision=?",
                       (request["request"], request["version"])).fetchone()[0]
    return {"request": request["request"], "version": request["version"], "quote_count": total, "reservations": stats}


def supplies(db, data):
    code = catalog.key(data.get("supplier"), "supplier")
    content = [row for row in catalog.offers(db, active_only=False) if row["supplier"] == code]
    active = [row for row in content if row["active"] and row["available"]]
    bounds = {row["category"] for row in active}
    return {"supplier": code, "offers": len(content), "active_offers": len(active),
            "categories": sorted(bounds), "available_packs": sum(row["available"] for row in active)}


def quote_detail(db, data):
    identifier = orders.quote_id(data.get("quote"))
    row = orders.get_quote(db, identifier)
    return {"quote": identifier, "request": row["request"], "version": row["revision"], **row["package"]}


def supplier_matrix(db, data):
    profile = requirements.read(db, data)
    allowed = set(profile["supplier_allow"])
    result = {}
    for row in catalog.offers(db):
        supplier = row["supplier"]
        if allowed and supplier not in allowed:
            continue
        if supplier not in result:
            result[supplier] = {"supplier": supplier, "shipping_cents": row["shipping_cents"], "lines": set()}
        result[supplier]["lines"].update(line["line"] for line in profile["lines"] if not requirements.inspect(line, row))
    return {"request": profile["request"], "suppliers": [
        {**item, "lines": sorted(item["lines"])} for _, item in sorted(result.items()) if item["lines"]
    ]}


def demand_snapshot(db, data):
    profile = requirements.read(db, data)
    directory = {row["category"]: [] for row in profile["lines"]}
    allowed = set(profile["supplier_allow"])
    for row in catalog.offers(db):
        if row["category"] in directory and (not allowed or row["supplier"] in allowed):
            directory[row["category"]].append(row)
    coverage = []
    for line in profile["lines"]:
        valid = [row for row in directory[line["category"]] if not requirements.inspect(line, row)]
        coverage.append({"line": line["line"], "unit": line["unit"], "needed": line["quantity"],
                         "compatible_offers": len(valid),
                         "listed_units": sum(row["available"] * row["pack_size"] for row in valid)})
    return {"request": profile["request"], "version": profile["version"], "coverage": coverage}


ACTIONS = {
    "register_material": catalog.material,
    "material_profile": catalog.material_profile,
    "register_supplier": catalog.supplier,
    "set_inventory": catalog.offer,
    "browse_inventory": review_inventory,
    "supplier_stock": supplies,
    "save_supply_request": requirements.save,
    "read_supply_request": requirements.read,
    "explain_compatibility": insight,
    "supplier_coverage": supplier_matrix,
    "demand_snapshot": demand_snapshot,
    "quote_substitutes": recommend,
    "recommend_relaxation": recommend_relaxation,
    "register_waiver": waivers.register,
    "read_waiver": waivers.read,
    "revoke_waiver": waivers.revoke,
    "quote_details": quote_detail,
    "recheck_quote": quote_status,
    "reserve_package": orders.reserve,
    "confirm_reservation": confirm,
    "cancel_reservation": cancel,
    "inspect_reservation": orders.inspect,
    "list_reservations": orders.reservations,
    "request_status": summary,
}

REPLAY_ACTIONS = ("register_material",)
