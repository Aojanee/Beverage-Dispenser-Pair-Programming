"""GUI adapter contract tests against the shared integrated application."""
import unittest

from beverage_backend.application import create_demo_application
from beverage_backend.gui_backend import IntegratedGUIBackend


class IntegratedGUIBackendTests(unittest.TestCase):
    def setUp(self):
        self.application = create_demo_application()
        self.backend = IntegratedGUIBackend(self.application)

    def tearDown(self):
        self.application.close()

    def test_lists_live_ingredients_and_machine_status(self):
        ingredients = self.backend.list_ingredients()

        self.assertGreater(len(ingredients), 0)
        self.assertTrue(self.backend.machine_sellable("M01"))
        for item in ingredients:
            self.assertIsInstance(item.ingredient_id, str)
            self.assertIsInstance(item.name, str)
            self.assertIsInstance(item.unit_price, int)
            self.assertIsInstance(item.enabled, bool)
            self.assertIsNotNone(item.available_quantity)

    def test_creates_and_cancels_order_through_sales_backend(self):
        order = self.backend.create_order("M01", {"I001": 2, "I003": 3})

        self.assertEqual(order.payable_amount, 600)
        self.assertEqual(order.order_status, "pending_payment")
        self.assertEqual(order.payment_status, "unpaid")

        cancelled = self.backend.cancel_order(order.order_id)

        self.assertEqual(cancelled.order_status, "cancelled")
        self.assertEqual(cancelled.payment_status, "unpaid")

    def test_payment_and_production_use_integrated_modules(self):
        order = self.backend.create_order("M01", {"I001": 2, "I003": 3})
        self.application.raw_machine.plan_dispense(order.order_id, "SUCCESS")

        result = self.backend.pay(order.order_id)

        self.assertEqual(result.order_status, "completed")
        self.assertEqual(result.payment_status, "paid")
        self.assertEqual(result.production_status, "success")
        self.assertEqual(result.inventory_status, "settled")


if __name__ == "__main__":
    unittest.main()
