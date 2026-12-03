"""Order creation must check current availability without creating stock holds."""
import unittest
from unittest.mock import patch

from beverage_backend.application import create_demo_application
from beverage_backend.gui_backend import IntegratedGUIBackend
from data_maintenance.models import OperationResult
from sales.sales import RecipeItem, SalesError
from test_sales_integration import Clock, Payment


class OrderPrecheckTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.payment = Payment()
        self.app = create_demo_application(clock=self.clock, payment=self.payment)
        self.addCleanup(self.app.close)

    def create(self, app=None):
        app = app or self.app
        return app.sales.create_order('M01', [RecipeItem('I001', 1), RecipeItem('I003', 3)])

    def stock(self, app=None):
        app = app or self.app
        return app.inventory.list_inventory().data['items']

    def assert_no_published_order(self, app=None):
        app = app or self.app
        self.assertEqual(app.sales._orders, {})
        self.assertEqual(app.inventory_port._orders, {})
        self.assertEqual(self.payment.charges, 0)

    def test_shortage_leaves_no_order_context_stock_hold_or_charge(self):
        with create_demo_application(initial_servings=2, payment=self.payment, clock=self.clock) as app:
            before = self.stock(app)
            with self.assertRaises(SalesError) as error:
                self.create(app)
            self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
            shortage = error.exception.shortages[0]
            self.assertEqual((shortage.name, shortage.amount, shortage.unit), ('水', 50, 'ml'))
            self.assert_no_published_order(app)
            self.assertEqual(self.stock(app), before)
            self.assertEqual(app.inventory.get_ledger().data['items'], [])

    def test_successful_creation_reads_stock_without_reserving(self):
        before = self.stock()
        order = self.create()
        self.assertEqual((order.order_status, order.inventory_status), ('pending_payment', 'not_reserved'))
        self.assertEqual(self.stock(), before)
        self.assertEqual(self.payment.charges, 0)
        self.assertEqual(len(self.app.sales._orders), 1)
        self.assertEqual(len(self.app.inventory_port._orders), 1)

    def test_existing_reservations_reduce_creation_availability(self):
        with create_demo_application(initial_servings=3, payment=self.payment, clock=self.clock) as app:
            first = self.create(app)
            self.assertEqual(app.sales.reserve_order(first.order_id).inventory_status, 'reserved')
            before = self.stock(app)
            with self.assertRaises(SalesError) as error:
                app.sales.create_order('M01', [RecipeItem('I001', 1), RecipeItem('I003', 1)])
            self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
            self.assertEqual(error.exception.shortages[0].amount, 50)
            self.assertEqual(self.stock(app), before)
            self.assertEqual(set(app.sales._orders), {first.order_id})
            self.assertEqual(set(app.inventory_port._orders), {first.order_id})
            self.assertEqual(self.payment.charges, 0)

    def test_stock_taken_after_creation_is_checked_again_before_charge(self):
        with create_demo_application(initial_servings=3, payment=self.payment, clock=self.clock) as app:
            first = self.create(app)
            second = self.create(app)
            self.assertEqual(app.sales.reserve_order(second.order_id).inventory_status, 'reserved')
            result = app.sales.pay(first.order_id)
            self.assertEqual(result.error_code, 'INSUFFICIENT_STOCK')
            self.assertEqual(result.payment_status, 'unpaid')
            self.assertEqual(self.payment.charges, 0)
            self.assertEqual(app.inventory.get_available_stock('I003').data['item']['reserved_qty'], 150)
            self.assertEqual(app.raw_machine.get_dispense_result(first.order_id).status, 'NOT_FOUND')

    def test_stock_check_timeout_blocks_creation(self):
        before = self.stock()
        with patch.object(self.app.inventory, 'check_stock', side_effect=TimeoutError('unavailable')):
            with self.assertRaises(SalesError) as error:
                self.create()
        self.assertEqual(error.exception.code, 'STOCK_CHECK_PENDING')
        self.assert_no_published_order()
        self.assertEqual(self.stock(), before)

    def test_stock_check_system_error_blocks_creation(self):
        with patch.object(self.app.inventory, 'check_stock',
                          return_value=OperationResult(False, 'SYSTEM_ERROR', 'db unavailable')):
            with self.assertRaises(SalesError) as error:
                self.create()
        self.assertEqual(error.exception.code, 'SYSTEM_ERROR')
        self.assert_no_published_order()

    def test_contradictory_stock_check_success_is_not_accepted(self):
        with patch.object(self.app.inventory, 'check_stock',
                          return_value=OperationResult(True, 'OK', 'invalid check', stock_deducted=True)):
            with self.assertRaises(SalesError) as error:
                self.create()
        self.assertEqual(error.exception.code, 'INVALID_INVENTORY_RESULT')
        self.assert_no_published_order()

    def test_shortage_recommends_any_feasible_presets_without_reserving(self):
        with create_demo_application(initial_servings=2, payment=self.payment, clock=self.clock) as app:
            before = self.stock(app)
            backend = IntegratedGUIBackend(app)
            with self.assertRaises(SalesError) as error:
                backend.create_order('M01', {'I001': 1, 'I003': 3})
            result = error.exception
            self.assertEqual(result.code, 'INSUFFICIENT_STOCK')
            # These need less water than the failed cart; don't constrain suggestions to its quantities.
            self.assertEqual({r['drink_id'] for r in result.recommendations}, {'D002', 'D004', 'D006'})
            self.assertIsNone(result.recommendation_error)
            self.assertEqual(self.stock(app), before)
            self.assert_no_published_order(app)

    def test_no_feasible_preset_is_an_empty_successful_recommendation_query(self):
        with create_demo_application(initial_servings=0, payment=self.payment, clock=self.clock) as app:
            with self.assertRaises(SalesError) as error:
                IntegratedGUIBackend(app).create_order('M01', {'I001': 1, 'I003': 1})
            self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
            self.assertEqual(error.exception.recommendations, ())
            self.assertIsNone(error.exception.recommendation_error)
            self.assert_no_published_order(app)

    def test_recommendation_failure_does_not_replace_the_original_shortage(self):
        with create_demo_application(initial_servings=2, payment=self.payment, clock=self.clock) as app:
            with patch.object(app.ingredients, 'recommend_recipe', side_effect=TimeoutError('recommendation unavailable')):
                with self.assertRaises(SalesError) as error:
                    IntegratedGUIBackend(app).create_order('M01', {'I001': 1, 'I003': 3})
            self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
            self.assertEqual(error.exception.shortages[0].name, '水')
            self.assertEqual(error.exception.recommendations, ())
            self.assertIn('recommendation unavailable', error.exception.recommendation_error)
            self.assert_no_published_order(app)

    def test_recommendations_exclude_recipes_that_need_uncalibrated_slots(self):
        self.app.ingredients.save_ingredient('I004', amount_per_serving=5)
        self.assertTrue(self.app.inventory.adjust_stock(request_id='less-water', ingredient_id='I003',
                                                        delta_qty=-400, operator='test', reason='test stock').success)
        with self.assertRaises(SalesError) as error:
            IntegratedGUIBackend(self.app).create_order('M01', {'I001': 1, 'I003': 3})
        self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
        self.assertEqual({r['drink_id'] for r in error.exception.recommendations}, {'D006'})
        self.assert_no_published_order()
