from service.domain import workflow
from tests._art import ArtCase


class WorkflowTests(ArtCase):
    def setUp(self):
        super().setUp()
        self.save()

    def test_quote_details_preserve_price_and_plan(self):
        package = self.quote()
        receipt = workflow.quote_detail(self.db, package)
        self.assertEqual(receipt["request"], "studio-orders")
        self.assertEqual(receipt["lines"], package["lines"])
        self.assertEqual(receipt["total_cents"], package["total_cents"])

    def test_supplier_coverage_groups_lines_in_deterministic_order(self):
        coverage = self.call("supplier_coverage", request="studio-orders")
        self.assertEqual(coverage["suppliers"], [
            {"supplier": "annex", "shipping_cents": 110, "lines": ["paper-stock"]},
            {"supplier": "central", "shipping_cents": 180, "lines": ["class-brushes", "paper-stock"]},
        ])

    def test_compatibility_details_explain_why_offer_was_filtered(self):
        result = self.call("explain_compatibility", request="studio-orders", line="paper-stock", offer="plain-ten")
        self.assertEqual(result["offers"][0]["blockers"], ["archival", "gsm"])
        self.assertFalse(result["offers"][0]["compatible"])

    def test_request_summary_counts_only_current_quote_version(self):
        self.quote()
        old = self.call("request_status", request="studio-orders")
        self.assertEqual(old["quote_count"], 1)
        self.save(version=2)
        new = self.call("request_status", request="studio-orders")
        self.assertEqual(new["quote_count"], 0)

    def test_unavailable_inventory_not_eligible_but_still_explainable(self):
        self.call("register_supplier", supplier="annex", shipping_cents=110, active=False)
        detail = self.call("explain_compatibility", request="studio-orders", line="paper-stock", offer="cellulose-five")
        self.assertIn("supplier-inactive", detail["offers"][0]["blockers"])
        self.assertEqual(self.call("supplier_stock", supplier="annex")["available_packs"], 0)

    def test_quote_recheck_reacts_to_live_supplier_change(self):
        package = self.quote()
        self.assertEqual(self.call("recheck_quote", quote=package["quote"])["state"], "valid")
        self.call("register_supplier", supplier="central", shipping_cents=190)
        stale = self.call("recheck_quote", quote=package["quote"])
        self.assertEqual(stale["state"], "stale")
        self.assertIn("Shipping", stale["reason"])

    def test_coverage_snapshot_reports_raw_units_without_counting_incompatible_goods(self):
        snapshot = self.call("demand_snapshot", request="studio-orders")
        self.assertEqual(snapshot["coverage"], [
            {"line": "class-brushes", "unit": "piece", "needed": 2, "compatible_offers": 1, "listed_units": 4},
            {"line": "paper-stock", "unit": "sheet", "needed": 10, "compatible_offers": 2, "listed_units": 30},
        ])
