from service.domain import catalog, combination, requirements
from tests._art import ArtCase, LINE, OFFERS


class CombinationTests(ArtCase):
    def compute(self, **changes):
        self.save(**changes)
        profile = requirements.read(self.db, {"request": "studio-orders"})
        inventory = {item["offer"]: item for item in catalog.offers(self.db)}
        return combination.packages(profile, inventory, 8)

    def test_prefers_matching_paper_and_consolidates_shipping(self):
        plans, metadata = self.compute()
        first = plans[0]
        self.assertEqual(first["shipping_cents"], 180)
        self.assertEqual(first["total_cents"], 790)
        self.assertEqual(first["preference_penalty"], 0)
        self.assertGreater(metadata["searched"], 1)

    def test_catalog_compatibility_does_not_imply_budget_feasibility(self):
        plans, details = self.compute(budget_cents=600)
        self.assertEqual(plans, [])
        self.assertEqual(details["uncovered"], [])
        self.assertGreater(details["pruned"]["budget"], 0)

    def test_combination_respects_aggregate_inventory_between_lines(self):
        lines = [LINE, LINE | {"line": "evening", "quantity": 5}]
        plans, report = self.compute(lines=lines, supplier_allow=["central"])
        self.assertEqual(plans, [])
        self.assertEqual(report["uncovered"], [])
        self.assertGreater(report["pruned"]["shared-stock"], 0)

    def test_two_specs_can_fill_a_single_line(self):
        catalog.offer(self.db, OFFERS[0] | {"available": 1, "expected_revision": 1})
        plans, _ = self.compute(lines=[LINE])
        self.assertEqual([pack["offer"] for pack in plans[0]["lines"][0]["packs"]], ["cellulose-five", "cotton-five"])
        self.assertEqual(plans[0]["lines"][0]["quantity"], 10)

    def test_supplier_cap_preserves_only_one_vendors_pack(self):
        plans, metadata = self.compute(supplier_cap=1)
        self.assertEqual(len(plans), 1)
        self.assertGreater(metadata["pruned"]["supplier-cap"], 0)

    def test_search_never_returns_silently_truncated_exact_results(self):
        search = combination.Search(limit=1)
        demand = requirements.component(LINE)
        with self.assertRaisesRegex(ValueError, "supported limit"):
            combination.line_options(demand, [self.stock("cotton-five")], 1_000, search)

    def test_uncovered_lines_distinguished_from_cross_line_conflicts(self):
        plans, metadata = self.compute(supplier_allow=["annex"])
        self.assertEqual(plans, [])
        self.assertEqual(metadata["uncovered"], ["class-brushes"])

    def test_prunes_redundant_pack_even_when_offer_order_hides_it(self):
        row = self.stock("cotton-five")
        selection = [row | {"offer": "small-one", "pack_size": 1}, row | {"offer": "exact-five"}]
        demand = requirements.component(LINE | {"quantity": 5, "max_extra": 2})
        search = combination.Search()
        options = combination.line_options(demand, selection, 1000, search)
        self.assertEqual([entry["takes"] for entry in options], [(('exact-five', 1),)])
        self.assertEqual(search.rejected["redundant-pack"], 2)
