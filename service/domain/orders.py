"""Persist reproducible quotes and reserve or restore pack inventory atomically."""
from collections import Counter
from hashlib import sha256
import json

from . import catalog, requirements, waivers


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_quotes(
            quote TEXT PRIMARY KEY, request TEXT REFERENCES art_requests(request),
            revision INTEGER NOT NULL, package TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS art_orders(
            reservation TEXT PRIMARY KEY, quote TEXT REFERENCES art_quotes(quote),
            state TEXT NOT NULL CHECK(state IN ('reserved','confirmed','cancelled'))
        )
    """)
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS art_orders_one_live_quote
        ON art_orders(quote) WHERE state IN ('reserved','confirmed')
    """)


def quote(db, profile, package):
    encoded = json.dumps(package, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    signature = sha256(f'{profile["request"]}:{profile["version"]}:{encoded}'.encode()).hexdigest()
    db.execute("INSERT OR IGNORE INTO art_quotes VALUES(?,?,?,?)",
               (signature, profile["request"], profile["version"], encoded))
    return {"quote": signature, **package}


def quote_id(value):
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError("quote must be a 64-character lowercase hex identifier")
    return value


def get_quote(db, signature):
    item = db.execute("SELECT * FROM art_quotes WHERE quote=?", (signature,)).fetchone()
    if not item:
        raise ValueError("Unknown quote")
    return {**dict(item), "package": json.loads(item["package"])}


def counts(package):
    allocations = Counter()
    references = {}
    for item in package["lines"]:
        for pack in item["packs"]:
            offer = pack["offer"]
            allocations[offer] += pack["packs"]
            references[offer] = pack
    return allocations, references


def validate(db, quote_record):
    profile = requirements.read(db, quote_record)
    if profile["version"] != quote_record["revision"]:
        raise ValueError("Supply request changed; obtain a new quote")
    package = quote_record["package"]
    if package.get("waiver") is not None:
        waivers.require_usable(db, package["waiver"], quote_record["request"])
    quantities, references = counts(package)
    postings = {}
    for offer, quantity in quantities.items():
        live = db.execute("""
            SELECT o.available,o.revision,o.pack_cents,s.active,s.shipping_cents
            FROM art_offers o JOIN art_suppliers s USING(supplier) WHERE o.offer=?
        """, (offer,)).fetchone()
        reference = references[offer]
        if live is None or not live["active"] or quantity > live["available"]:
            raise ValueError("Offer stock or availability changed; obtain a new quote")
        if (live["revision"], live["pack_cents"]) != (reference["revision"], reference["pack_cents"]):
            raise ValueError("Offer revision changed; obtain a new quote")
        postings[reference["supplier"]] = live["shipping_cents"]
    if sum(postings.values()) != package["shipping_cents"]:
        raise ValueError("Shipping cost changed; obtain a new quote")
    return quantities


def record(db, name):
    previous = db.execute("SELECT * FROM art_orders WHERE reservation=?", (name,)).fetchone()
    return dict(previous) if previous else None


def reserve(db, data):
    identifier = catalog.key(data.get("reservation"), "reservation")
    signature = quote_id(data.get("quote"))
    previous = record(db, identifier)
    if previous:
        if previous["quote"] != signature:
            raise ValueError("Reservation identifier already refers to a different quote")
        return previous
    if db.execute("SELECT 1 FROM art_orders WHERE quote=? AND state<>'cancelled'", (signature,)).fetchone():
        raise ValueError("Quote already has a live reservation")
    selected = get_quote(db, signature)
    quantities = validate(db, selected)
    for offer, count in quantities.items():
        db.execute("UPDATE art_offers SET available=available-?,revision=revision+1 WHERE offer=?", (count, offer))
    db.execute("INSERT INTO art_orders VALUES(?,?,'reserved')", (identifier, signature))
    return record(db, identifier)


def transition(db, data, target):
    name = catalog.key(data.get("reservation"), "reservation")
    previous = record(db, name)
    if previous is None:
        raise ValueError("Unknown reservation")
    if previous["state"] == target:
        return previous
    if previous["state"] != "reserved":
        raise ValueError("Only open reservations can be finalized")
    if target == "cancelled":
        selected = get_quote(db, previous["quote"])
        quantities, _ = counts(selected["package"])
        for code, count in quantities.items():
            db.execute("UPDATE art_offers SET available=available+?,revision=revision+1 WHERE offer=?", (count, code))
    db.execute("UPDATE art_orders SET state=? WHERE reservation=?", (target, name))
    return record(db, name)


def inspect(db, data):
    name = catalog.key(data.get("reservation"), "reservation")
    order = record(db, name)
    if order is None:
        raise ValueError("Unknown reservation")
    quote_record = get_quote(db, order["quote"])
    package = quote_record["package"]
    return {**order, "request": quote_record["request"], "version": quote_record["revision"],
            "waiver": package.get("waiver"), "package": package}


def reservations(db, data):
    profile = requirements.read(db, data)
    state = data.get("state")
    if state is not None and state not in ("reserved", "confirmed", "cancelled"):
        raise ValueError("Unknown reservation state")
    maximum = catalog.int_range(data.get("limit", 20), "limit", 1, 100)
    rows = db.execute("""
        SELECT reservation,o.state,o.quote,q.revision FROM art_orders o JOIN art_quotes q USING(quote)
        WHERE q.request=? AND (? IS NULL OR o.state=?) ORDER BY reservation LIMIT ?
    """, (profile["request"], state, state, maximum))
    return {"request": profile["request"], "reservations": [dict(row) for row in rows]}
