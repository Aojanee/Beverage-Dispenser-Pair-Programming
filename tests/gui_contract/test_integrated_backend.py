"""Headless tests of backend fields and transactions handed to the GUI author."""
import unittest
from unittest.mock import patch

from GUI.backend import SalesServiceBackend
from beverage_backend.application import create_demo_application
from beverage_backend.gui_backend import IntegratedGUIBackend
from sales.sales import SalesError


class IntegratedBackendTest(unittest.TestCase):
    def setUp(self):
        self.app = create_demo_application()
        self.addCleanup(self.app.close)
        self.backend = IntegratedGUIBackend(self.app)

    def create(self):
        return self.backend.create_order('M01', {'I001': 2, 'I003': 3})

    def test_original_adapter_accepts_explicit_attribute_providers(self):
        backend = SalesServiceBackend(self.app.sales, self.app.ingredient_port, self.app.machine)
        self.assertEqual(backend.list_ingredients()[0].ingredient_id, 'I001')
        self.assertEqual(backend.pay(backend.create_order('M01', {'I001': 1}).order_id).order_status, 'completed')
        with self.assertRaises(ValueError):
            SalesServiceBackend(self.app.sales, None, self.app.machine)

    def test_real_purchase_converts_machine_id_and_integer_cents(self):
        order = self.create()
        self.assertEqual((order.machine_id, order.payable_amount), ('M01', 600))
        self.assertIs(type(order.payable_amount), int)
        paid = self.backend.pay(order.order_id)
        self.assertEqual((paid.order_status, paid.inventory_status), ('completed', 'settled'))
        self.assertEqual(self.backend.get_order_status(order.order_id), paid)

    def test_inventory_display_uses_available_servings_and_does_not_hold(self):
        self.assertEqual(self.backend.list_ingredients()[0].available_quantity, 10)
        order = self.create()
        self.app.sales.reserve_order(order.order_id)
        item = self.backend.list_ingredients()[0]
        self.assertEqual((item.available_quantity, item.unit), (8, '份'))
        self.assertEqual(self.app.inventory.get_available_stock('I001').data['item']['reserved_qty'], 60)

    def test_disabled_stock_and_changed_calibration_are_not_selectable(self):
        self.app.ingredients.save_ingredient('I001', amount_per_serving=15)
        self.assertFalse(self.backend.list_ingredients()[0].enabled)
        with self.app.inventory.db.transaction() as conn:
            conn.execute("UPDATE inventory SET enabled=0 WHERE ingredient_id='I002'")
        self.assertFalse(self.backend.list_ingredients()[1].enabled)

    def test_partial_refund_is_visible_and_not_completed(self):
        order = self.create()
        self.app.raw_machine.plan_dispense(order.order_id, 'PARTIAL')
        result = self.backend.pay(order.order_id)
        self.assertEqual((result.order_status, result.payment_status, result.production_status),
                         ('refunded', 'refunded', 'partial_consumption'))
        self.assertEqual(result.inventory_status, 'settled')

    def test_cancellation_uses_original_order(self):
        order = self.create()
        self.assertEqual(self.backend.cancel_order(order.order_id).order_status, 'cancelled')
        self.assertEqual(self.backend.get_order_status(order.order_id).order_status, 'cancelled')

    def test_shortages_keep_name_base_amount_and_unit(self):
        with create_demo_application(initial_servings=2) as app:
            backend = IntegratedGUIBackend(app)
            with self.assertRaises(SalesError) as error:
                backend.create_order('M01', {'I001': 1, 'I003': 3})
            self.assertEqual(error.exception.code, 'INSUFFICIENT_STOCK')
            shortage = error.exception.shortages[0]
            self.assertEqual((shortage.name, shortage.amount, shortage.unit),
                             ('水', 50, 'ml'))

    def test_query_error_propagates_without_fake_available_stock(self):
        with patch.object(self.app.inventory, 'list_inventory', side_effect=TimeoutError('unavailable')):
            with self.assertRaises(TimeoutError):
                self.backend.list_ingredients()

    def test_unknown_order_and_invalid_recipe_remain_identifiable(self):
        with self.assertRaises(SalesError) as error:
            self.backend.get_order_status('missing')
        self.assertEqual(error.exception.code, 'ORDER_NOT_FOUND')
        with self.assertRaises(SalesError):
            self.backend.create_order('M01', {'I001': True})
