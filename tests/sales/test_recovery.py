"""Deterministic transaction-boundary probes, with real inventory and equipment."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from beverage_backend.application import create_demo_application
from sales.sales import DispenseResult, RecipeItem, SalesError
from test_sales_integration import Clock, Payment


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.payment = Payment()
        self.app = create_demo_application(clock=self.clock, payment=self.payment)
        self.addCleanup(self.app.close)

    def create(self):
        return self.app.sales.create_order('M01', [RecipeItem('I001', 2), RecipeItem('I003', 3)])

    def stock(self):
        return self.app.inventory.get_available_stock('I001').data['item']

    def test_not_found_holds_until_deadline_then_refunds(self):
        order = self.create()
        with patch.object(self.app.machine, 'dispense', side_effect=TimeoutError):
            self.app.sales.pay(order.order_id)
        self.clock.advance(11)
        self.assertEqual(self.app.sales.get_order_status(order.order_id).production_status, 'unknown')
        self.assertEqual(self.stock()['reserved_qty'], 60)
        self.assertEqual(self.payment.refunds, 0)
        self.clock.advance()
        self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'refunded')
        self.assertEqual(self.stock()['reserved_qty'], 0)
        self.assertEqual(self.stock()['stock_qty'], 300)
        self.assertEqual(self.payment.refunds, 1)

    def test_seen_processing_then_not_found_does_not_infer_no_consumption(self):
        order = self.create()
        with patch.object(self.app.machine, 'dispense', return_value=DispenseResult('PROCESSING')):
            self.app.sales.pay(order.order_id)
        self.clock.advance(30)
        status = self.app.sales.get_order_status(order.order_id)
        self.assertEqual(status.production_status, 'unknown')
        self.assertEqual(self.payment.refunds, 0)
        self.assertEqual(self.stock()['reserved_qty'], 60)

    def test_delayed_request_expires_and_never_consumes(self):
        order = self.create()
        requests = []
        def delayed(request):
            requests.append(request)
            self.clock.advance(11)
            return self.app.raw_machine.dispense(request)
        with patch.object(self.app.machine, 'dispense', side_effect=delayed):
            result = self.app.sales.pay(order.order_id)
        self.assertEqual(result.order_status, 'refunded')
        self.assertEqual(self.stock()['stock_qty'], 300)
        self.assertEqual(self.app.raw_machine.dispense(requests[0]).status, 'DISPENSE_EXPIRED')
        self.assertEqual(self.stock()['reserved_qty'], 0)

    def test_partial_settlement_response_loss_defers_refund_until_acknowledged(self):
        order = self.create()
        self.app.raw_machine.plan_dispense(order.order_id, 'PARTIAL')
        original = self.app.inventory_port.settle
        def lost(order_id):
            original(order_id)
            raise TimeoutError('stock committed; response lost')
        with patch.object(self.app.inventory_port, 'settle', side_effect=lost):
            pending = self.app.sales.pay(order.order_id)
        self.assertEqual(pending.inventory_status, 'settling')
        self.assertEqual(self.payment.refunds, 0)
        self.assertEqual(self.stock()['stock_qty'], 240)
        self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'refunded')
        self.assertEqual(self.payment.refunds, 1)
        self.assertEqual(self.stock()['stock_qty'], 240)

    def test_partial_refund_response_loss_only_queries(self):
        order = self.create()
        self.app.raw_machine.plan_dispense(order.order_id, 'PARTIAL')
        self.payment.lose_refund = True
        self.assertEqual(self.app.sales.pay(order.order_id).order_status, 'refund_pending')
        self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'refunded')
        self.assertEqual((self.payment.charges, self.payment.refunds), (1, 1))
        self.assertEqual(self.stock()['stock_qty'], 240)

    def test_refund_failure_remains_visible_and_does_not_reissue(self):
        order = self.create()
        self.app.raw_machine.plan_dispense(order.order_id, 'FAIL')
        with patch.object(self.payment, 'refund', return_value='FAILED') as refund:
            status = self.app.sales.pay(order.order_id)
            self.assertEqual((status.order_status, status.error_code), ('refund_pending', 'REFUND_FAILED'))
            for _ in range(3):
                self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'refund_pending')
            self.assertEqual(refund.call_count, 1)
        self.assertEqual(self.stock()['reserved_qty'], 0)

    def test_reservation_response_loss_then_cancel_reuses_original_hold(self):
        order = self.create()
        original = self.app.inventory_port.reserve
        def lost(*args):
            original(*args)
            raise TimeoutError('reserved; response lost')
        with patch.object(self.app.inventory_port, 'reserve', side_effect=lost):
            self.assertEqual(self.app.sales.pay(order.order_id).inventory_status, 'reserving')
        self.assertEqual(self.stock()['reserved_qty'], 60)
        self.assertEqual(self.app.sales.cancel_order(order.order_id).order_status, 'cancelled')
        self.assertEqual(self.stock()['reserved_qty'], 0)
        self.assertEqual(self.payment.charges, 0)

    def test_invalid_recipes_have_no_financial_or_inventory_effect(self):
        recipes = ([RecipeItem('UNKNOWN', 1)], [RecipeItem('I001', True)],
                   [RecipeItem('I001', 0)], [RecipeItem('I001', 1.5)], [RecipeItem('I003', 1)])
        for items in recipes:
            with self.subTest(items=items), self.assertRaises(SalesError):
                self.app.sales.create_order('M01', items)
        self.app.ingredients.save_ingredient('I001', enabled=False)
        with self.assertRaises(SalesError):
            self.create()
        self.assertEqual((self.payment.charges, self.stock()['reserved_qty']), (0, 0))

    def test_zero_price_is_integer_cents_and_completes(self):
        self.app.ingredients.save_ingredient('I001', unit_price=0)
        order = self.create()
        self.assertIs(type(order.payable_amount), int)
        self.assertEqual(order.payable_amount, 0)
        self.assertEqual(self.app.sales.pay(order.order_id).order_status, 'completed')
        self.assertEqual(self.app.inventory.get_user_summary(user_id=self.app.session_id).data['buy_count'], 1)

    def test_concurrent_duplicate_payment_charges_and_produces_once(self):
        order = self.create()
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(lambda _: self.app.sales.pay(order.order_id), range(8)))
        self.assertTrue(all(s.order_status == 'completed' for s in statuses))
        self.assertEqual(self.payment.charges, 1)
        self.assertEqual(self.stock()['stock_qty'], 240)
        self.assertEqual(len(self.app.inventory.get_ledger().data['items']), 2)

    def test_invalid_user_and_order_ids_are_domain_errors(self):
        for user in ('', ' user ', [], 7):
            with self.subTest(user=user), self.assertRaises(SalesError):
                self.app.sales.create_order('M01', [RecipeItem('I001', 1)], user_id=user)
        for order_id in ('', [], 7, 'missing'):
            with self.subTest(order_id=order_id), self.assertRaises(SalesError):
                self.app.sales.get_order_status(order_id)
