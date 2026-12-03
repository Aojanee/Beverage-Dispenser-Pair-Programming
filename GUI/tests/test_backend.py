import unittest
from backend import DemoBackend


class DemoBackendTests(unittest.TestCase):
    def setUp(self):
        self.backend = DemoBackend()

    def test_create_and_pay(self):
        order = self.backend.create_order("M01", {"ING_MILK": 2, "ING_TEA": 1})
        self.assertEqual(order.payable_amount, 800)
        paid = self.backend.pay(order.order_id)
        self.assertEqual(paid.order_status, "completed")
        self.assertEqual(paid.payment_status, "paid")
        self.assertEqual(paid.production_status, "success")

    def test_cancel_pending_order(self):
        order = self.backend.create_order("M01", {"ING_TEA": 1})
        cancelled = self.backend.cancel_order(order.order_id)
        self.assertEqual(cancelled.order_status, "cancelled")

    def test_fail_leads_to_refund_pending(self):
        self.backend.set_next_production_result("fail")
        order = self.backend.create_order("M01", {"ING_PEARL": 1})
        failed = self.backend.pay(order.order_id)
        self.assertEqual(failed.order_status, "refund_pending")
        self.assertEqual(failed.payment_status, "refund_pending")

    def test_reject_empty_cart(self):
        with self.assertRaises(ValueError):
            self.backend.create_order("M01", {})


if __name__ == "__main__":
    unittest.main()
