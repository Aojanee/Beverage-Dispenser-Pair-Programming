import unittest
from unittest.mock import patch

from beverage_backend.application import create_demo_application
from sales.sales import DemoPayment, RecipeItem, SalesError


class Clock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds=1):
        self.now += seconds


class Payment(DemoPayment):
    def __init__(self):
        super().__init__()
        self.charges = self.refunds = 0
        self.declined = self.lose_charge = self.lose_refund = False

    def charge(self, order_id, amount):
        self.charges += 1
        if self.declined:
            return 'FAILED'
        result = super().charge(order_id, amount)
        if self.lose_charge:
            self.lose_charge = False
            raise TimeoutError('charged but response lost')
        return result

    def refund(self, order_id, amount):
        self.refunds += 1
        result = super().refund(order_id, amount)
        if self.lose_refund:
            self.lose_refund = False
            raise TimeoutError('refunded but response lost')
        return result


class SalesIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.payment = Payment()
        self.app = create_demo_application(payment=self.payment, clock=self.clock)
        self.addCleanup(self.app.close)

    def create(self, **kwargs):
        return self.app.sales.create_order('M01', [RecipeItem('I001', 2), RecipeItem('I003', 3)], **kwargs)

    def stock(self, ingredient_id='I001'):
        return self.app.inventory.get_available_stock(ingredient_id).data['item']

    def summary(self, user_id=None):
        return self.app.inventory.get_user_summary(user_id=user_id or self.app.session_id).data

    def test_normal_purchase_records_once(self):
        order = self.create()
        self.assertEqual(order.payable_amount, 600)
        self.assertEqual(self.app.sales.pay(order.order_id).order_status, 'completed')
        for _ in range(3):
            self.app.sales.pay(order.order_id)
            self.app.sales.get_order_status(order.order_id)
        self.assertEqual((self.payment.charges, self.payment.refunds), (1, 0))
        self.assertEqual(self.stock()['stock_qty'], 240)
        self.assertEqual(self.summary()['buy_count'], 1)
        self.assertEqual(self.summary()['total_amount_cents'], 600)

    def test_partial_consumption_auto_refunds_in_full_without_restocking(self):
        order = self.create()
        self.app.raw_machine.plan_dispense(order.order_id, 'PARTIAL')
        result = self.app.sales.pay(order.order_id)
        self.assertEqual(result.order_status, 'refunded')
        self.assertEqual(result.production_status, 'partial_consumption')
        self.assertEqual(result.inventory_status, 'settled')
        self.assertEqual((self.payment.charges, self.payment.refunds), (1, 1))
        self.assertEqual(self.stock()['stock_qty'], 240)
        self.assertEqual(self.stock('I003')['stock_qty'], 500)
        self.assertEqual(self.stock('I003')['reserved_qty'], 0)
        self.assertEqual(self.summary()['buy_count'], 0)

    def test_failed_payment_waits_for_release_confirmation(self):
        self.payment.declined = True
        order = self.create()
        original = self.app.inventory_port.release_reservation
        calls = []
        def release(order_id):
            calls.append(order_id)
            if len(calls) == 1:
                raise TimeoutError('release response unknown')
            return original(order_id)
        with patch.object(self.app.inventory_port, 'release_reservation', side_effect=release):
            pending = self.app.sales.pay(order.order_id)
            self.assertEqual(pending.order_status, 'payment_failed_pending_release')
            result = self.app.sales.get_order_status(order.order_id)
            self.assertEqual(result.order_status, 'payment_failed')
        self.assertEqual(self.stock()['reserved_qty'], 0)
        self.assertEqual(self.stock()['stock_qty'], 300)

    def test_malformed_items_are_domain_errors(self):
        for items in ([None], [{'ingredient_id': 'I001', 'quantity': 1}], [RecipeItem([], 1)]):
            with self.subTest(items=items), self.assertRaises(SalesError):
                self.app.sales.create_order('M01', items)
        self.assertEqual(self.payment.charges, 0)

    def test_permanent_reservation_error_still_allows_cancellation(self):
        order = self.create()
        self.app.ingredients.save_ingredient('I001', enabled=False)
        result = self.app.sales.pay(order.order_id)
        self.assertEqual(result.error_code, 'INGREDIENT_DISABLED')
        self.assertEqual(self.app.sales.cancel_order(order.order_id).order_status, 'cancelled')
        self.assertEqual(self.payment.charges, 0)

    def test_sale_fact_response_loss_reuses_the_same_timestamp(self):
        order = self.create()
        original = self.app.inventory.record_completed_sale
        calls = []
        def record(**kwargs):
            calls.append(kwargs)
            result = original(**kwargs)
            if len(calls) == 1:
                raise TimeoutError('recorded but response lost')
            return result
        with patch.object(self.app.inventory, 'record_completed_sale', side_effect=record):
            result = self.app.sales.pay(order.order_id)
            self.assertEqual(result.error_code, 'SALE_RECORD_PENDING')
            self.clock.advance(5)
            self.assertIsNone(self.app.sales.get_order_status(order.order_id).error_code)
        self.assertEqual(calls[0]['sold_at'], calls[1]['sold_at'])
        self.assertEqual(self.summary()['buy_count'], 1)

    def test_machine_response_loss_queries_without_a_second_dispense(self):
        order = self.create()
        original = self.app.machine.dispense
        calls = []
        def dispense(request):
            calls.append(request)
            original(request)
            raise TimeoutError('dispensed but response lost')
        with patch.object(self.app.machine, 'dispense', side_effect=dispense):
            self.assertEqual(self.app.sales.pay(order.order_id).production_status, 'unknown')
            self.clock.advance()
            self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'completed')
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.stock()['stock_qty'], 240)

    def test_charge_response_loss_is_queried_not_recharged(self):
        self.payment.lose_charge = True
        order = self.create()
        self.assertEqual(self.app.sales.pay(order.order_id).payment_status, 'processing')
        self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'completed')
        self.assertEqual(self.payment.charges, 1)

    def test_insufficient_stock_prevents_order_creation(self):
        with create_demo_application(initial_servings=2, payment=self.payment, clock=self.clock) as app:
            with self.assertRaises(SalesError) as error:
                app.sales.create_order('M01', [RecipeItem('I001', 1), RecipeItem('I003', 3)])
            self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
            self.assertEqual(error.exception.shortages[0].name, '水')
            self.assertEqual(self.payment.charges, 0)

    def test_price_change_does_not_reprice_existing_order(self):
        order = self.create()
        self.app.ingredients.save_ingredient('I001', unit_price=400)
        self.assertEqual(self.app.sales.pay(order.order_id).payable_amount, 600)
        self.assertEqual(self.app.sales.get_order_snapshot(order.order_id).unit_prices[0][1], 300)

    def test_cancellation_with_and_without_a_reservation(self):
        for reserve in (False, True):
            order = self.create()
            if reserve:
                self.app.sales.reserve_order(order.order_id)
            self.assertEqual(self.app.sales.cancel_order(order.order_id).order_status, 'cancelled')
            self.assertEqual(self.app.sales.cancel_order(order.order_id).order_status, 'cancelled')
        self.assertEqual(self.stock()['stock_qty'], 300)
        self.assertEqual(self.stock()['reserved_qty'], 0)
        self.assertEqual(self.payment.charges, 0)

    def test_anonymous_session_is_not_a_global_guest(self):
        first = self.create()
        self.assertEqual(self.app.inventory_port.user_for_order(first.order_id), self.app.session_id)
        with create_demo_application() as other:
            self.assertNotEqual(self.app.session_id, other.session_id)

    def test_explicit_user_and_custom_recipe_statistics(self):
        for _ in range(2):
            order = self.create(user_id='USER-1')
            self.assertEqual(self.app.sales.pay(order.order_id).order_status, 'completed')
        summary = self.summary('USER-1')
        self.assertEqual(summary['buy_count'], 2)
        self.assertEqual(summary['total_amount_cents'], 1200)
        self.assertTrue(summary['favorite_drink'].startswith('CUSTOM-'))

    def test_refund_response_loss_is_queried_not_reissued(self):
        self.payment.lose_refund = True
        order = self.create()
        self.app.raw_machine.plan_dispense(order.order_id, 'FAIL')
        self.assertEqual(self.app.sales.pay(order.order_id).order_status, 'refund_pending')
        self.assertEqual(self.app.sales.get_order_status(order.order_id).order_status, 'refunded')
        self.assertEqual(self.payment.refunds, 1)
        self.assertEqual(self.stock()['stock_qty'], 300)
