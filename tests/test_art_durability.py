from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from tests._art import request, seed


class DurabilityTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "art.sqlite3"
        self.reopen()
        seed(self.call)
        self.call("save_supply_request", **request())

    def reopen(self):
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def call(self, name, *, request_id=None, **data):
        return self.app.dispatch(name, data, request_id)[0]

    def quote(self):
        return self.call("quote_substitutes", request="studio-orders", limit=1)["packages"][0]["quote"]

    def test_persistence_through_cancel_after_restart(self):
        selected = self.quote()
        self.call("reserve_package", quote=selected, reservation="art-class")
        self.reopen()
        details = self.call("inspect_reservation", reservation="art-class")
        self.assertEqual(details["package"]["preference_penalty"], 0)
        self.assertEqual(details["package"]["total_cents"], 790)
        self.call("cancel_reservation", reservation="art-class")
        self.reopen()
        suppliers = self.call("supplier_stock", supplier="central")
        self.assertEqual(suppliers["available_packs"], 9)

    def test_two_reservations_do_not_overdraw_shared_pack_stock(self):
        selected = self.quote()
        gate = Barrier(2)

        def reserve(name):
            gate.wait(timeout=10)
            try:
                return self.call("reserve_package", reservation=name, quote=selected)["state"]
            except ServiceError:
                return "blocked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(reserve, ("north-class", "south-class")))
        self.assertEqual(results, ["blocked", "reserved"])
        counts = self.call("request_status", request="studio-orders")["reservations"]
        self.assertEqual(counts, {"reserved": 1, "confirmed": 0, "cancelled": 0})

    def test_reused_request_id_recomputes_volatile_inventory(self):
        selected = self.quote()
        before = self.call("recheck_quote", request_id="same-estimate", quote=selected)
        self.assertEqual(before["state"], "valid")
        self.call("reserve_package", reservation="art-class", quote=selected)
        after = self.call("recheck_quote", request_id="same-estimate", quote=selected)
        self.assertEqual(after["state"], "stale")
