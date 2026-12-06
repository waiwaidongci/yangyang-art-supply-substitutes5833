from service.domain import orders
from tests._art import ArtCase


class WaiverTests(ArtCase):
    def setUp(self):
        super().setUp()
        # Cotton stock is gone and the budget no longer covers the cellulose plan (800 > 700).
        self.call("set_inventory", offer="cotton-five", supplier="central", spec="cotton-paper",
                  pack_size=5, pack_cents=210, available=0, expected_revision=1)
        self.save(budget_cents=700)
        self.call("register_waiver", waiver="paper-relief", request="studio-orders",
                  relaxed={"paper-stock": ["gsm", "archival"]}, cap_cents=200)

    def add_offset_stock(self):
        self.call("register_material", spec="offset-paper", category="paper", label="Offset paper",
                  properties={"format": "a-four", "finish": "smooth",
                              "archival": "acid-free", "gsm": 240})
        self.call("set_inventory", offer="offset-ten", supplier="central", spec="offset-paper",
                  pack_size=10, pack_cents=100, available=3)

    def quote_with_waiver(self):
        result = self.call("quote_substitutes", request="studio-orders",
                           waiver="paper-relief", limit=1)
        self.assertEqual(result["status"], "quoted")
        return result["packages"][0]

    def test_original_budget_cannot_fill_the_order(self):
        result = self.call("quote_substitutes", request="studio-orders", limit=1)
        self.assertEqual(result["status"], "no-package")

    def test_recommendation_prefers_subset_when_top_up_is_equal(self):
        self.add_offset_stock()
        result = self.call("recommend_relaxation", request="studio-orders")
        self.assertEqual(result["status"], "recommended")
        plan = result["recommendation"]
        # Relaxing gsm alone reaches 470 (top-up 0); also relaxing archival only
        # lowers the total to 430, not the top-up, so the smaller change wins.
        self.assertEqual(plan["relaxed"], {"paper-stock": ["gsm"]})
        self.assertEqual(plan["top_up_cents"], 0)
        self.assertEqual(plan["total_cents"], 470)
        self.assertEqual(plan["waiver"], "paper-relief")

    def test_recommendation_reports_minimum_top_up_for_full_order(self):
        self.save(version=2, budget_cents=400)
        result = self.call("recommend_relaxation", request="studio-orders")
        plan = result["recommendation"]
        # Only plain paper fits 400 + 200, and it needs both specifications relaxed.
        self.assertEqual(plan["relaxed"], {"paper-stock": ["archival", "gsm"]})
        self.assertEqual(plan["top_up_cents"], 30)
        self.assertEqual(plan["total_cents"], 430)
        self.assertEqual(plan["budget_cents"], 400)
        self.assertEqual(plan["cap_cents"], 200)

    def test_waiver_cap_bounds_the_top_up(self):
        self.save(version=2, budget_cents=400)
        self.call("register_waiver", waiver="tight-relief", request="studio-orders",
                  relaxed={"paper-stock": ["gsm", "archival"]}, cap_cents=20)
        result = self.call("recommend_relaxation", request="studio-orders", waiver="tight-relief")
        self.assertEqual(result["status"], "no-package")
        self.assertEqual(result["considered"],
                         [{"waiver": "tight-relief", "cap_cents": 20, "feasible": False}])

    def test_quoted_package_records_waiver_and_top_up(self):
        package = self.quote_with_waiver()
        self.assertEqual(package["waiver"], "paper-relief")
        self.assertEqual(package["total_cents"], 430)
        self.assertEqual(package["top_up_cents"], 0)

    def test_reservation_readback_names_the_waiver_used(self):
        package = self.quote_with_waiver()
        orders.reserve(self.db, {"quote": package["quote"], "reservation": "weekend-class"})
        receipt = self.call("inspect_reservation", reservation="weekend-class")
        self.assertEqual(receipt["waiver"], "paper-relief")
        self.assertEqual(receipt["package"]["waiver"], "paper-relief")
        self.assertEqual(self.stock("plain-ten")["available"], 4)

    def test_revoked_waiver_blocks_new_quotes_and_reservations(self):
        package = self.quote_with_waiver()
        self.call("revoke_waiver", waiver="paper-relief")
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.call("quote_substitutes", request="studio-orders", waiver="paper-relief", limit=1)
        with self.assertRaisesRegex(ValueError, "revoked"):
            orders.reserve(self.db, {"quote": package["quote"], "reservation": "late-class"})
        stale = self.call("recheck_quote", quote=package["quote"])
        self.assertEqual(stale["state"], "stale")
        self.assertIn("revoked", stale["reason"])

    def test_reservation_made_before_revoke_still_ships(self):
        package = self.quote_with_waiver()
        item = {"quote": package["quote"], "reservation": "early-class"}
        orders.reserve(self.db, item)
        self.call("revoke_waiver", waiver="paper-relief")
        receipt = self.call("inspect_reservation", reservation="early-class")
        self.assertEqual(receipt["state"], "reserved")
        self.assertEqual(receipt["waiver"], "paper-relief")
        self.assertEqual(self.call("confirm_reservation", reservation="early-class")["state"], "confirmed")
        self.assertEqual(self.stock("plain-ten")["available"], 4)

    def test_reservation_retry_after_revoke_does_not_deduct_twice(self):
        package = self.quote_with_waiver()
        item = {"quote": package["quote"], "reservation": "retry-class"}
        orders.reserve(self.db, item)
        self.call("revoke_waiver", waiver="paper-relief")
        self.assertEqual(orders.reserve(self.db, item)["state"], "reserved")
        self.assertEqual(self.stock("plain-ten")["available"], 4)
        self.assertEqual(self.stock("brush-two")["available"], 1)

    def test_waiver_terms_are_immutable_and_revoke_is_idempotent(self):
        terms = {"waiver": "paper-relief", "request": "studio-orders",
                 "relaxed": {"paper-stock": ["gsm", "archival"]}, "cap_cents": 200}
        self.assertEqual(self.call("register_waiver", **terms)["state"], "active")
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.call("register_waiver", **terms | {"cap_cents": 300})
        self.call("revoke_waiver", waiver="paper-relief")
        self.assertEqual(self.call("revoke_waiver", waiver="paper-relief")["state"], "revoked")
        self.assertEqual(self.call("register_waiver", **terms)["state"], "revoked")

    def test_waiver_validation_rejects_bad_terms(self):
        with self.assertRaisesRegex(ValueError, "Unknown supply request"):
            self.call("register_waiver", waiver="bad-waiver", request="ghost-request",
                      relaxed={}, cap_cents=10)
        with self.assertRaisesRegex(ValueError, "unknown request line"):
            self.call("register_waiver", waiver="bad-waiver", request="studio-orders",
                      relaxed={"ghost-line": ["gsm"]}, cap_cents=10)
        with self.assertRaisesRegex(ValueError, "mandatory"):
            self.call("register_waiver", waiver="bad-waiver", request="studio-orders",
                      relaxed={"paper-stock": ["finish"]}, cap_cents=10)
        with self.assertRaisesRegex(ValueError, "object"):
            self.call("register_waiver", waiver="bad-waiver", request="studio-orders",
                      relaxed=["gsm"], cap_cents=10)
        with self.assertRaisesRegex(ValueError, "cap_cents"):
            self.call("register_waiver", waiver="bad-waiver", request="studio-orders",
                      relaxed={"paper-stock": ["gsm"]}, cap_cents=-1)

    def test_slips_cannot_be_combined(self):
        self.call("register_waiver", waiver="second-relief", request="studio-orders",
                  relaxed={"paper-stock": ["gsm"]}, cap_cents=100)
        with self.assertRaises(ValueError):
            self.call("quote_substitutes", request="studio-orders",
                      waiver=["paper-relief", "second-relief"], limit=1)
        with self.assertRaises(ValueError):
            self.call("recommend_relaxation", request="studio-orders",
                      waiver=["paper-relief", "second-relief"])

    def test_waiver_from_another_request_is_rejected(self):
        self.call("save_supply_request", request="other-orders", version=1, budget_cents=700,
                  lines=[{"line": "paper-stock", "category": "paper", "quantity": 10,
                          "must": {"gsm": [250, 320]}}])
        with self.assertRaisesRegex(ValueError, "different supply request"):
            self.call("quote_substitutes", request="other-orders", waiver="paper-relief", limit=1)

    def test_unknown_or_revoked_waiver_cannot_drive_recommendation(self):
        with self.assertRaisesRegex(ValueError, "Unknown waiver"):
            self.call("recommend_relaxation", request="studio-orders", waiver="ghost-waiver")
        self.call("revoke_waiver", waiver="paper-relief")
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.call("recommend_relaxation", request="studio-orders", waiver="paper-relief")
        self.assertEqual(self.call("read_waiver", waiver="paper-relief")["state"], "revoked")


class WaiverBaselineTests(ArtCase):
    def setUp(self):
        super().setUp()
        self.save()

    def test_relaxation_is_not_recommended_when_original_order_already_fits(self):
        result = self.call("recommend_relaxation", request="studio-orders")
        self.assertEqual(result["status"], "recommended")
        plan = result["recommendation"]
        self.assertIsNone(plan["waiver"])
        self.assertEqual(plan["relaxed"], {})
        self.assertEqual(plan["top_up_cents"], 0)
        self.assertEqual(plan["total_cents"], 790)
        self.assertEqual(result["considered"], [])
