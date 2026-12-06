"""Approval slips: named specifications may relax within a fixed top-up cap."""
import json

from . import catalog, requirements


MAX_RELAXED_ITEMS = 8


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_waivers(
            waiver TEXT PRIMARY KEY,
            request TEXT NOT NULL REFERENCES art_requests(request),
            relaxed TEXT NOT NULL,
            cap_cents INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('active','revoked'))
        )
    """)


def relaxations(raw, profile):
    if not isinstance(raw, dict):
        raise ValueError("Relaxed specifications must be an object keyed by request line")
    lines = {line["line"]: line for line in profile["lines"]}
    clean = {}
    for name, fields in raw.items():
        line = lines.get(catalog.key(name, "line"))
        if line is None:
            raise ValueError("Waiver refers to an unknown request line")
        if not isinstance(fields, list) or not fields:
            raise ValueError("Each relaxed line names at least one mandatory specification")
        chosen = sorted({catalog.key(field, "specification") for field in fields})
        if any(field not in line["must"] for field in chosen):
            raise ValueError("Waiver can only relax mandatory specifications")
        clean[line["line"]] = chosen
    if sum(len(fields) for fields in clean.values()) > MAX_RELAXED_ITEMS:
        raise ValueError("Waiver relaxes too many specifications; split the approval")
    return clean


def row(record):
    return {"waiver": record["waiver"], "request": record["request"],
            "relaxed": json.loads(record["relaxed"]), "cap_cents": record["cap_cents"],
            "state": record["state"]}


def register(db, data):
    code = catalog.key(data.get("waiver"), "waiver")
    profile = requirements.read(db, data)
    relaxed = relaxations(data.get("relaxed", {}), profile)
    cap = catalog.int_range(data.get("cap_cents"), "cap_cents", 0, 10_000_000)
    encoded = json.dumps(relaxed, sort_keys=True)
    previous = db.execute("SELECT * FROM art_waivers WHERE waiver=?", (code,)).fetchone()
    if previous:
        if (previous["request"], previous["relaxed"], previous["cap_cents"]) != (profile["request"], encoded, cap):
            raise ValueError("Waiver terms are immutable")
        return row(previous)  # Re-registration never reactivates a revoked slip.
    db.execute("INSERT INTO art_waivers VALUES(?,?,?,?,'active')",
               (code, profile["request"], encoded, cap))
    return row(get(db, code))


def get(db, code):
    record = db.execute("SELECT * FROM art_waivers WHERE waiver=?", (code,)).fetchone()
    if record is None:
        raise ValueError("Unknown waiver")
    return record


def read(db, data):
    return row(get(db, catalog.key(data.get("waiver"), "waiver")))


def revoke(db, data):
    code = catalog.key(data.get("waiver"), "waiver")
    get(db, code)
    db.execute("UPDATE art_waivers SET state='revoked' WHERE waiver=?", (code,))
    return row(get(db, code))


def require_usable(db, code, request):
    record = get(db, code)
    if record["request"] != request:
        raise ValueError("Waiver belongs to a different supply request")
    if record["state"] != "active":
        raise ValueError("Waiver is revoked; obtain a new quote")
    return record


def active_for_request(db, request):
    return db.execute("""
        SELECT * FROM art_waivers WHERE request=? AND state='active' ORDER BY waiver
    """, (request,)).fetchall()


def relaxed_profile(profile, relaxed, cap_cents):
    """Drop the approved mandatory specifications and raise the budget by the cap."""
    lines = []
    for line in profile["lines"]:
        skipped = set(relaxed.get(line["line"], ()))
        must = {name: value for name, value in line["must"].items() if name not in skipped}
        lines.append({**line, "must": must})
    return {**profile, "lines": lines, "budget_cents": profile["budget_cents"] + cap_cents}
