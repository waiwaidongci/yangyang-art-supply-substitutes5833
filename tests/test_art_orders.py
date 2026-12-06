from service.domain import orders
from tests._art import ArtCase


class OrderTests(ArtCase):
    def setUp(self):
        super().setUp()
        self.save()
        self.selected = self.quote()
        self.item = {"quote": self.selected["quote"], "reservation": "spring-stock"}

    def test_pack_decrement_and_cancel_are_both_idempotent(self):
        self.assertEqual(orders.reserve(self.db, self.item)["state"], "reserved")
        self.assertEqual(orders.reserve(self.db, self.item)["state"], "reserved")
        self.assertEqual(self.stock("cotton-five")["available"], 0)
        self.assertEqual(self.stock("brush-two")["available"], 1)
        for _ in range(2):
            self.assertEqual(orders.transition(self.db, self.item, "cancelled")["state"], "cancelled")
        self.assertEqual(self.stock("cotton-five")["available"], 2)
        self.assertEqual(self.stock("brush-two")["available"], 2)

    def test_open_quote_cannot_be_reserved_under_a_second_identifier(self):
        orders.reserve(self.db, self.item)
        with self.assertRaisesRegex(ValueError, "live reservation"):
            orders.reserve(self.db, self.item | {"reservation": "second-order"})

    def test_request_revision_invalidates_previous_quote(self):
        self.save(version=2)
        with self.assertRaisesRegex(ValueError, "request changed"):
            orders.reserve(self.db, self.item)
        self.assertEqual(self.stock("cotton-five")["available"], 2)

    def test_shipping_changes_invalidate_quote(self):
        self.call("register_supplier", supplier="central", shipping_cents=181)
        with self.assertRaisesRegex(ValueError, "Shipping cost"):
            orders.reserve(self.db, self.item)
        self.assertEqual(self.stock("cotton-five")["available"], 2)

    def test_confirmed_order_retains_quote_and_cannot_restore_stock(self):
        orders.reserve(self.db, self.item)
        orders.transition(self.db, self.item, "confirmed")
        with self.assertRaisesRegex(ValueError, "open reservations"):
            orders.transition(self.db, self.item, "cancelled")
        receipt = orders.inspect(self.db, self.item)
        self.assertEqual(receipt["state"], "confirmed")
        self.assertEqual(receipt["package"]["total_cents"], 790)
        self.assertEqual(self.stock("cotton-five")["available"], 0)

    def test_stale_quote_rechecked_after_cancel(self):
        orders.reserve(self.db, self.item)
        orders.transition(self.db, self.item, "cancelled")
        with self.assertRaisesRegex(ValueError, "revision changed"):
            orders.reserve(self.db, self.item | {"reservation": "second-stock"})

    def test_historic_reservation_list_filters_terminal_status(self):
        orders.reserve(self.db, self.item)
        orders.transition(self.db, self.item, "confirmed")
        self.save(version=2)
        result = orders.reservations(self.db, {"request": "studio-orders", "state": "confirmed"})
        self.assertEqual([item["revision"] for item in result["reservations"]], [1])
        self.assertEqual(orders.reservations(self.db, {"request": "studio-orders", "state": "reserved"})["reservations"], [])
