from copy import deepcopy
import sqlite3
from unittest import TestCase

from service.domain import workflow


MATERIALS = [
    {"spec": "cotton-paper", "category": "paper", "label": "Cotton paper",
     "properties": {"format": "a-four", "finish": "rough", "archival": "acid-free", "gsm": 300}},
    {"spec": "cellulose-paper", "category": "paper", "label": "Cellulose paper",
     "properties": {"format": "a-four", "finish": "smooth", "archival": "acid-free", "gsm": 270}},
    {"spec": "plain-paper", "category": "paper", "label": "Plain paper",
     "properties": {"format": "a-four", "finish": "smooth", "archival": "untreated", "gsm": 120}},
    {"spec": "flat-brush", "category": "brush", "label": "Flat brush",
     "properties": {"fiber": "synthetic", "shape": "flat", "width-mm": 14}},
]
SUPPLIERS = [{"supplier": "central", "shipping_cents": 180}, {"supplier": "annex", "shipping_cents": 110}]
OFFERS = [
    {"offer": "cotton-five", "supplier": "central", "spec": "cotton-paper", "pack_size": 5, "pack_cents": 210, "available": 2},
    {"offer": "cellulose-five", "supplier": "annex", "spec": "cellulose-paper", "pack_size": 5, "pack_cents": 160, "available": 4},
    {"offer": "brush-two", "supplier": "central", "spec": "flat-brush", "pack_size": 2, "pack_cents": 190, "available": 2},
    {"offer": "plain-ten", "supplier": "central", "spec": "plain-paper", "pack_size": 10, "pack_cents": 60, "available": 5},
]
LINE = {"line": "paper-stock", "category": "paper", "quantity": 10, "max_extra": 0,
        "must": {"gsm": [250, 320], "archival": ["acid-free"]}, "prefer": {"gsm": [290, 310]}}
BRUSH = {"line": "class-brushes", "category": "brush", "quantity": 2, "max_extra": 0,
         "must": {"fiber": ["synthetic"], "width-mm": [12, 20]}}


def request(lines=None, **values):
    return {"request": "studio-orders", "version": 1, "budget_cents": 1000, "supplier_cap": 2,
            "lines": deepcopy([LINE, BRUSH] if lines is None else lines), **values}


def seed(callback):
    for action, rows in (("register_material", MATERIALS), ("register_supplier", SUPPLIERS), ("set_inventory", OFFERS)):
        for data in rows:
            callback(action, **data)


class ArtCase(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(self.db.close)
        workflow.configure(self.db)
        seed(self.call)

    def call(self, action, **data):
        return workflow.ACTIONS[action](self.db, data)

    def save(self, **changes):
        return self.call("save_supply_request", **request(**changes))

    def quote(self, limit=1):
        return self.call("quote_substitutes", request="studio-orders", limit=limit)["packages"][0]

    def stock(self, offer):
        rows = self.call("browse_inventory", active_only=False)["offers"]
        return next(item for item in rows if item["offer"] == offer)
