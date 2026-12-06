from service.domain import requirements
from tests._art import ArtCase, BRUSH, LINE, request


class RequirementsTests(ArtCase):
    def test_invalid_preference_cannot_override_required_interval(self):
        line = LINE | {"prefer": {"gsm": [180, 210]}}
        with self.assertRaisesRegex(ValueError, "mandatory"):
            requirements.component(line)

    def test_preference_and_compatibility_are_separate(self):
        demand = requirements.component(LINE)
        honest = self.stock("cellulose-five")
        plain = self.stock("plain-ten")
        self.assertEqual(requirements.inspect(demand, honest), [])
        self.assertEqual(requirements.preference_cost(demand, honest), 1)
        self.assertEqual(requirements.inspect(demand, plain), ["archival", "gsm"])

    def test_excluded_specification_even_when_in_range(self):
        demand = requirements.component(LINE | {"exclude_specs": ["cotton-paper"]})
        self.assertEqual(requirements.inspect(demand, self.stock("cotton-five")), ["excluded-specification"])

    def test_duplicate_line_rejected(self):
        with self.assertRaisesRegex(ValueError, "unique"):
            requirements.save(self.db, request(lines=[LINE, LINE]))

    def test_canonical_line_order_is_eligible_for_replay(self):
        first = requirements.save(self.db, request(lines=[LINE, BRUSH]))
        second = requirements.save(self.db, request(lines=[BRUSH, LINE]))
        self.assertEqual(first["checksum"], second["checksum"])
        profile = requirements.read(self.db, {"request": "studio-orders"})
        self.assertEqual([line["line"] for line in profile["lines"]], ["class-brushes", "paper-stock"])

    def test_requirements_version_changes_without_rewriting_previous_receipt(self):
        requirements.save(self.db, request())
        with self.assertRaisesRegex(ValueError, "move forward"):
            requirements.save(self.db, request(budget_cents=200))
        requirements.save(self.db, request(version=2, budget_cents=200))
        self.assertEqual(requirements.read(self.db, {"request": "studio-orders"})["budget_cents"], 200)
