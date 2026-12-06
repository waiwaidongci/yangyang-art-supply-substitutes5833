"""Catalog immutable material specifications and track purchasable pack inventory."""
import json
import re

KEY = re.compile(r"[a-z][a-z0-9-]{1,47}\Z")
UNITS = {"sheet", "milliliter", "piece", "meter"}
PROPERTIES = {
    "paper": {"unit": "sheet", "options": {"format", "finish", "archival"}, "numeric": {"gsm"}},
    "paint": {"unit": "milliliter", "options": {"base", "color", "opacity"}, "numeric": set()},
    "brush": {"unit": "piece", "options": {"fiber", "shape"}, "numeric": {"width-mm"}},
    "cord": {"unit": "meter", "options": {"fiber", "color"}, "numeric": {"diameter-mm"}},
}


def key(value, field):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase identifier")
    return value


def int_range(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer between {low} and {high}")
    return value


def text(value, field, maximum=100):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(f"{field} needs text up to {maximum} characters")
    return value.strip()


def category(value):
    if not isinstance(value, str) or value not in PROPERTIES:
        raise ValueError("Unsupported material category")
    return value


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_specs(
            spec TEXT PRIMARY KEY, category TEXT NOT NULL, label TEXT NOT NULL, properties TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_suppliers(
            supplier TEXT PRIMARY KEY, shipping_cents INTEGER NOT NULL, active INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_offers(
            offer TEXT PRIMARY KEY, supplier TEXT REFERENCES art_suppliers(supplier),
            spec TEXT REFERENCES art_specs(spec), pack_size INTEGER NOT NULL, unit TEXT NOT NULL,
            pack_cents INTEGER NOT NULL, available INTEGER NOT NULL, revision INTEGER NOT NULL
        )
    """)


def material(db, data):
    identifier = key(data.get("spec"), "spec")
    family = category(data.get("category"))
    label = text(data.get("label"), "material")
    schema = PROPERTIES[family]
    raw = data.get("properties")
    if not isinstance(raw, dict) or raw.keys() != schema["options"] | schema["numeric"]:
        raise ValueError("Provide exactly the properties defined for this category")
    values = {name: key(raw[name], name) for name in schema["options"]}
    values.update({name: int_range(raw[name], name, 1, 3000) for name in schema["numeric"]})
    encoded = json.dumps(values, sort_keys=True)
    previous = db.execute("SELECT category,label,properties FROM art_specs WHERE spec=?", (identifier,)).fetchone()
    if previous and tuple(previous) != (family, label, encoded):
        raise ValueError("Material properties are immutable")
    db.execute("INSERT OR IGNORE INTO art_specs VALUES(?,?,?,?)", (identifier, family, label, encoded))
    return {"spec": identifier, "category": family, "properties": values}


def supplier(db, data):
    identifier = key(data.get("supplier"), "supplier")
    postage = int_range(data.get("shipping_cents"), "shipping_cents", 0, 100_000)
    active = data.get("active", True)
    if type(active) is not bool:
        raise ValueError("active must be boolean")
    db.execute("""
        INSERT INTO art_suppliers VALUES(?,?,?) ON CONFLICT(supplier)
        DO UPDATE SET shipping_cents=excluded.shipping_cents,active=excluded.active
    """, (identifier, postage, int(active)))
    return {"supplier": identifier, "shipping_cents": postage, "active": active}


def offer(db, data):
    code = key(data.get("offer"), "offer")
    seller = key(data.get("supplier"), "supplier")
    spec = key(data.get("spec"), "spec")
    material_row = db.execute("SELECT category FROM art_specs WHERE spec=?", (spec,)).fetchone()
    if not material_row or not db.execute("SELECT 1 FROM art_suppliers WHERE supplier=?", (seller,)).fetchone():
        raise ValueError("Unknown material or supplier")
    unit = PROPERTIES[material_row["category"]]["unit"]
    if data.get("unit", unit) != unit:
        raise ValueError("Pack units must match the material category")
    size = int_range(data.get("pack_size"), "pack_size", 1, 3000)
    cents = int_range(data.get("pack_cents"), "pack_cents", 1, 1_000_000)
    packs = int_range(data.get("available"), "available", 0, 10_000)
    expected = int_range(data.get("expected_revision", 0), "expected_revision", 0, 1_000_000)
    previous = db.execute("SELECT * FROM art_offers WHERE offer=?", (code,)).fetchone()
    if previous and (previous["spec"], previous["supplier"], previous["pack_size"]) != (spec, seller, size):
        raise ValueError("Offer specification, supplier and pack size are immutable")
    if previous and (previous["pack_cents"], previous["available"]) == (cents, packs):
        if expected in (previous["revision"], previous["revision"] - 1):
            return {"offer": code, "revision": previous["revision"], "available": packs}
    if expected != (previous["revision"] if previous else 0):
        raise ValueError("Offer revision changed")
    revision = expected + 1
    db.execute("""
        INSERT INTO art_offers VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(offer)
        DO UPDATE SET pack_cents=excluded.pack_cents,available=excluded.available,revision=excluded.revision
    """, (code, seller, spec, size, unit, cents, packs, revision))
    return {"offer": code, "revision": revision, "available": packs}


def offers(db, family=None, active_only=True):
    query = """
        SELECT o.*,s.category,s.label,s.properties,p.shipping_cents,p.active FROM art_offers o
        JOIN art_specs s USING(spec) JOIN art_suppliers p USING(supplier)
        WHERE (? IS NULL OR s.category=?) AND (?=0 OR (p.active=1 AND o.available>0))
        ORDER BY o.offer
    """
    for record in db.execute(query, (family, family, int(active_only))):
        yield {**dict(record), "properties": json.loads(record["properties"])}


def material_profile(db, data):
    identifier = key(data.get("spec"), "spec")
    profile = db.execute("SELECT * FROM art_specs WHERE spec=?", (identifier,)).fetchone()
    if profile is None:
        raise ValueError("Unknown material specification")
    inventory = [row for row in offers(db, profile["category"], active_only=False) if row["spec"] == identifier]
    available = [row for row in inventory if row["active"] and row["available"]]
    return {**dict(profile), "properties": json.loads(profile["properties"]),
            "unit": PROPERTIES[profile["category"]]["unit"],
            "available_units": sum(row["pack_size"] * row["available"] for row in available),
            "live_suppliers": sorted({row["supplier"] for row in available}),
            "listed_offers": [row["offer"] for row in inventory]}
