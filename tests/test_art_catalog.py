from service.domain import catalog
from tests._art import ArtCase, MATERIALS, OFFERS


class CatalogTests(ArtCase):
    def test_material_properties_cannot_reinterpret_inventory(self):
        with self.assertRaisesRegex(ValueError, "immutable"):
            catalog.material(self.db, MATERIALS[0] | {"properties": MATERIALS[0]["properties"] | {"gsm": 280}})
        self.assertEqual(self.stock("cotton-five")["properties"]["gsm"], 300)

    def test_properties_must_match_declared_category(self):
        with self.assertRaisesRegex(ValueError, "exactly"):
            catalog.material(self.db, MATERIALS[0] | {"properties": {"gsm": 270}})

    def test_offer_pack_unit_matches_category(self):
        with self.assertRaisesRegex(ValueError, "units"):
            catalog.offer(self.db, OFFERS[0] | {"unit": "piece"})

    def test_retried_offer_snapshot_keeps_revision(self):
        self.assertEqual(catalog.offer(self.db, OFFERS[0])["revision"], 1)
        update = OFFERS[0] | {"available": 6, "expected_revision": 1}
        self.assertEqual(catalog.offer(self.db, update)["revision"], 2)
        self.assertEqual(catalog.offer(self.db, update)["revision"], 2)

    def test_stock_change_rejects_stale_snapshot(self):
        catalog.offer(self.db, OFFERS[0] | {"available": 6, "expected_revision": 1})
        with self.assertRaisesRegex(ValueError, "revision"):
            catalog.offer(self.db, OFFERS[0] | {"available": 5, "expected_revision": 1})
        self.assertEqual(self.stock("cotton-five")["available"], 6)

    def test_inactive_supplier_is_filtered_from_stock_search(self):
        catalog.supplier(self.db, {"supplier": "central", "shipping_cents": 180, "active": False})
        self.assertEqual([offer["offer"] for offer in catalog.offers(self.db)], ["cellulose-five"])
        self.assertEqual(len(list(catalog.offers(self.db, active_only=False))), 4)

    def test_material_profile_converts_packs_to_units(self):
        result = catalog.material_profile(self.db, {"spec": "cotton-paper"})
        self.assertEqual((result["available_units"], result["unit"], result["live_suppliers"]), (10, "sheet", ["central"]))
