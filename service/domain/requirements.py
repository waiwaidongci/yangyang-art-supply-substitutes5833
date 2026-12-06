"""Validate substitution requirements and match packs by material constraints."""
import json
from hashlib import sha256

from . import catalog


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_requests(
            request TEXT PRIMARY KEY, version INTEGER NOT NULL, profile TEXT NOT NULL, checksum TEXT NOT NULL
        )
    """)


def keys(value, name, maximum):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError(f"{name} needs at most {maximum} identifiers")
    clean = sorted(catalog.key(entry, name) for entry in value)
    if len(set(clean)) != len(clean):
        raise ValueError(f"Duplicate {name}")
    return clean


def specifications(raw, schema, required):
    if not isinstance(raw, dict) or not raw.keys() <= schema["options"] | schema["numeric"]:
        raise ValueError("Unknown material constraint")
    result = {}
    for name, value in raw.items():
        if name in schema["numeric"]:
            if not isinstance(value, list) or len(value) != 2:
                raise ValueError("Numeric constraints use an inclusive minimum and maximum")
            low = catalog.int_range(value[0], name, 1, 3000)
            high = catalog.int_range(value[1], name, low, 3000)
            result[name] = [low, high]
        else:
            options = keys(value, name, 6)
            if not options or (not required and len(options) != 1):
                raise ValueError("Preferred properties name one desired value")
            result[name] = options
    return result


def verify_preference(required, preferred, schema):
    for field, target in preferred.items():
        minimum = required.get(field)
        if minimum is None:
            continue
        compatible = minimum[0] <= target[0] <= target[1] <= minimum[1] if field in schema["numeric"] else target[0] in minimum
        if not compatible:
            raise ValueError("Preferred value has to satisfy the mandatory constraint")


def component(raw):
    if not isinstance(raw, dict):
        raise ValueError("Every requested material is an object")
    identifier = catalog.key(raw.get("line"), "line")
    family = catalog.category(raw.get("category"))
    schema = catalog.PROPERTIES[family]
    unit = raw.get("unit", schema["unit"])
    if unit != schema["unit"]:
        raise ValueError("Request unit and material category do not match")
    quantity = catalog.int_range(raw.get("quantity"), "quantity", 1, 3000)
    excess = catalog.int_range(raw.get("max_extra", quantity), "max_extra", 0, 3000)
    required = specifications(raw.get("must", {}), schema, True)
    preferred = specifications(raw.get("prefer", {}), schema, False)
    verify_preference(required, preferred, schema)
    return {"line": identifier, "category": family, "unit": unit, "quantity": quantity,
            "max_extra": excess, "must": required, "prefer": preferred,
            "exclude_specs": keys(raw.get("exclude_specs", []), "excluded specification", 10)}


def save(db, data):
    code = catalog.key(data.get("request"), "request")
    version = catalog.int_range(data.get("version"), "version", 1, 1_000_000)
    items = data.get("lines")
    if not isinstance(items, list) or not 1 <= len(items) <= 5:
        raise ValueError("Provide one to five missing material lines")
    lines = sorted((component(raw) for raw in items), key=lambda item: item["line"])
    if len({item["line"] for item in lines}) != len(lines):
        raise ValueError("Request line identifiers must be unique")
    supplier_cap = catalog.int_range(data.get("supplier_cap", 2), "supplier cap", 1, 4)
    budget = catalog.int_range(data.get("budget_cents"), "budget_cents", 1, 10_000_000)
    profile = {
        "lines": lines, "supplier_cap": supplier_cap, "budget_cents": budget,
        "supplier_allow": keys(data.get("supplier_allow", []), "allowed supplier", 20),
    }
    encoded = json.dumps(profile, sort_keys=True, separators=(",", ":"))
    checksum = sha256(encoded.encode()).hexdigest()
    previous = db.execute("SELECT version,checksum FROM art_requests WHERE request=?", (code,)).fetchone()
    if previous and (version < previous["version"] or (version == previous["version"] and checksum != previous["checksum"])):
        raise ValueError("Request revisions must move forward")
    db.execute("""
        INSERT INTO art_requests VALUES(?,?,?,?) ON CONFLICT(request)
        DO UPDATE SET version=excluded.version, profile=excluded.profile, checksum=excluded.checksum
    """, (code, version, encoded, checksum))
    return {"request": code, "version": version, "lines": len(lines), "checksum": checksum}


def read(db, data):
    identifier = catalog.key(data.get("request"), "request")
    row = db.execute("SELECT * FROM art_requests WHERE request=?", (identifier,)).fetchone()
    if not row:
        raise ValueError("Unknown supply request")
    return {"request": identifier, "version": row["version"], "checksum": row["checksum"], **json.loads(row["profile"])}


def satisfies(properties, key, requirement):
    observed = properties[key]
    if type(observed) is int:
        return requirement[0] <= observed <= requirement[1]
    return observed in requirement


def inspect(line, inventory):
    failures = []
    if inventory["category"] != line["category"] or inventory["unit"] != line["unit"]:
        return ["different-category"]
    if inventory["spec"] in line["exclude_specs"]:
        failures.append("excluded-specification")
    for field, values in sorted(line["must"].items()):
        if not satisfies(inventory["properties"], field, values):
            failures.append(field)
    if inventory["pack_size"] > line["quantity"] + line["max_extra"]:
        failures.append("pack-too-large")
    return failures


def preference_cost(line, inventory):
    return sum(not satisfies(inventory["properties"], property_name, target)
               for property_name, target in line["prefer"].items())


def explain(line, inventory, profile):
    blockers = inspect(line, inventory)
    if profile["supplier_allow"] and inventory["supplier"] not in profile["supplier_allow"]:
        blockers.append("supplier-excluded")
    if not inventory["active"]:
        blockers.append("supplier-inactive")
    if inventory["available"] == 0:
        blockers.append("out-of-stock")
    detail = {"offer": inventory["offer"], "compatible": not blockers, "blockers": blockers,
              "spec": inventory["spec"]}
    if not blockers:
        detail["preference_penalty"] = preference_cost(line, inventory)
    return detail
