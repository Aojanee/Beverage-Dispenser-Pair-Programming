import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from beverage_backend.inventory import LiveIngredientCatalog, reservation_items
from beverage_backend.machine import MachineInventoryCoordinator, build_machine
from data_maintenance.service import DataMaintenanceService
from ingredient_service import IngredientService
from machine import models as m


class MachineInventoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        shutil.copytree(Path(__file__).parents[2] / 'ingredient_service/data', root / 'ingredients')
        self.food = IngredientService(root / 'ingredients')
        self.data = DataMaintenanceService(root / 'stock.sqlite3', LiveIngredientCatalog(self.food))
        self.assertTrue(self.data.seed_inventory([
            {'ingredient_id': i.ingredient_id, 'display_name': i.name, 'unit': i.unit,
             'stock_qty': i.amount_per_serving * 5, 'safety_stock': 0, 'enabled': i.enabled}
            for i in self.data.catalog.all()
        ]).success)
        self.machine = build_machine(self.data, capacity_servings=10, clock=lambda: 1_700_000_000.0)
        self.system = MachineInventoryCoordinator(self.machine, self.data)

    def reserve(self, order_id='O'):
        validation = self.food.validate_recipe(drink_id='D001')
        self.assertTrue(self.data.reserve_stock(order_id=order_id, user_id='U',
                                               items=reservation_items(validation)).success)

    def request(self, order_id='O', issued_at='2023-11-14T22:13:20Z'):
        saved = self.data.get_reservation(order_id).data['reservation']['items']
        return {'order_id': order_id, 'machineId': 'M01', 'issuedAt': issued_at, 'maxDelaySeconds': 10,
                'items': [{'ingredient_id': i['ingredient_id'], 'servings': i['servings']} for i in saved]}

    def slot(self, slot_id='A1'):
        return next(s for s in self.machine.availability('M01')['slots'] if s['slot_id'] == slot_id)

    def stock(self, ingredient_id='I001'):
        return self.data.get_available_stock(ingredient_id).data['item']

    def assert_balanced(self):
        for slot in self.machine.availability('M01')['slots']:
            stock = self.stock(slot['sku_id'])
            self.assertEqual(stock['stock_qty'], slot['qty_ref'] * slot['amount_per_serving'])
            self.assertEqual(stock['available_qty'], stock['stock_qty'] - stock['reserved_qty'])

    def test_success_and_retries_consume_and_settle_only_once(self):
        self.reserve()
        first = self.system.dispense(self.request())
        self.assertEqual(first.status, m.SUCCESS)
        self.assertEqual(self.system.dispense(self.request()), first)
        self.assertEqual(self.system.settle_production('O').code, 'SETTLED')
        self.assertEqual(self.system.settle_production('O').code, 'ALREADY_SETTLED')
        self.assertEqual(self.stock()['stock_qty'], 120)
        self.assertEqual(len(self.data.get_ledger(order_id='O').data['items']), 2)
        self.assert_balanced()

    def test_failure_without_consumption_releases_without_deducting(self):
        self.reserve()
        self.machine.plan_dispense('O', 'FAIL')
        self.assertEqual(self.system.dispense(self.request()).status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(self.system.settle_production('O').code, 'RELEASED')
        self.assertEqual(self.stock()['stock_qty'], 150)
        self.assertEqual(self.stock()['reserved_qty'], 0)
        self.assertFalse(self.system.is_sellable('M01'))
        self.assert_balanced()

    def test_partial_result_settles_only_consumed_snapshot_amount(self):
        self.reserve()
        self.machine.plan_dispense('O', 'PARTIAL')
        self.assertEqual(self.system.dispense(self.request()).status, m.PARTIAL_CONSUMPTION)
        self.assertEqual(self.system.settle_production('O').code, 'SETTLED')
        self.assertEqual(self.stock()['stock_qty'], 120)
        self.assertEqual(self.stock('I003')['stock_qty'], 250)
        self.assertEqual(self.stock('I003')['reserved_qty'], 0)
        self.assertEqual(len(self.data.get_ledger(order_id='O').data['items']), 1)
        self.assert_balanced()

    def test_unknown_result_keeps_the_reservation(self):
        self.reserve()
        self.assertEqual(self.system.settle_production('O').code, 'PRODUCTION_PENDING')
        self.assertEqual(self.stock()['reserved_qty'], 30)
        self.assertEqual(self.stock()['stock_qty'], 150)

    def test_old_order_uses_calibrated_snapshot_after_catalog_change(self):
        self.reserve()
        self.food.save_ingredient('I001', amount_per_serving=15)
        self.assertEqual(self.system.dispense(self.request()).status, m.SUCCESS)
        self.assertEqual(self.system.settle_production('O').code, 'SETTLED')
        self.assertEqual(self.stock()['stock_qty'], 120)
        self.assert_balanced()

    def test_new_specification_requires_slot_calibration_before_production(self):
        self.food.save_ingredient('I001', amount_per_serving=15)
        self.reserve()
        self.assertEqual(self.system.dispense(self.request()).status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(self.slot()['qty_ref'], 5)
        self.assertEqual(self.system.settle_production('O').code, 'RELEASED')
        with self.assertRaises(ValueError):
            self.system.restock('R', [{'slot_id': 'A1', 'servings': 1}])

    def test_restock_and_recreated_coordinator_do_not_double_apply(self):
        items = [{'slot_id': 'A1', 'servings': 2}]
        self.assertEqual(self.system.restock('R', items).code, 'OK')
        self.assertEqual(self.system.restock('R', items).code, 'ALREADY_APPLIED')
        restored = MachineInventoryCoordinator(self.machine, self.data)
        self.assertEqual(restored.restock('R', items).code, 'ALREADY_APPLIED')
        self.assertEqual(self.stock()['stock_qty'], 210)
        self.assertEqual(self.slot()['qty_ref'], 7)
        self.assert_balanced()

    def test_invalid_capacity_batch_has_no_side_effects(self):
        with self.assertRaises(ValueError):
            self.system.restock('R', [{'slot_id': 'A1', 'servings': 1}, {'slot_id': 'A3', 'servings': 99}])
        self.assertIsNone(self.system.restock_status('R'))
        self.assertEqual(self.stock()['stock_qty'], 150)
        self.assert_balanced()

    def test_data_response_loss_resumes_a_multi_item_restock(self):
        original = self.data.restock
        def lost_response(**kwargs):
            original(**kwargs)
            raise TimeoutError('data response lost after commit')
        items = [{'slot_id': 'A1', 'servings': 1}, {'slot_id': 'A3', 'servings': 2}]
        with patch.object(self.data, 'restock', side_effect=lost_response):
            self.assertEqual(self.system.restock('R', items).code, 'RESTOCK_PENDING')
        self.assertFalse(self.system.is_sellable('M01'))
        self.assertEqual(self.system.restock_status('R')['state'], 'DATA_PENDING')
        self.assertEqual(self.system.restock('R', items).code, 'OK')
        self.assertEqual(self.stock()['stock_qty'], 180)
        self.assertEqual(self.stock('I003')['stock_qty'], 350)
        self.assert_balanced()

    def test_machine_response_loss_is_idempotent_on_retry(self):
        original = self.machine.restock
        def lost_response(*args, **kwargs):
            original(*args, **kwargs)
            raise TimeoutError('machine response lost after applying')
        items = [{'slot_id': 'A1', 'servings': 1}]
        with patch.object(self.machine, 'restock', side_effect=lost_response):
            self.assertEqual(self.system.restock('R', items).code, 'RESTOCK_PENDING')
        self.assertEqual(self.system.restock_status('R')['state'], 'MACHINE_PENDING')
        restored = MachineInventoryCoordinator(self.machine, self.data)
        self.assertEqual(restored.restock('R', items).code, 'OK')
        self.assertEqual(self.slot()['qty_ref'], 6)
        self.assertEqual(self.stock()['stock_qty'], 180)
        self.assert_balanced()

    def test_pending_restock_blocks_orders_and_rejection_stays_queryable(self):
        self.reserve()
        items = [{'slot_id': 'A1', 'servings': 1}]
        with patch.object(self.machine, 'restock', side_effect=TimeoutError('unconfirmed')):
            self.assertEqual(self.system.restock('R', items).code, 'RESTOCK_PENDING')
        failed = self.system.dispense(self.request())
        self.assertEqual(failed.fail_reason, 'RESTOCK_PENDING')
        self.assertEqual(self.system.restock('OTHER', items).code, 'RESTOCK_PENDING')
        self.assertEqual(self.system.restock('R', items).code, 'OK')
        restored = MachineInventoryCoordinator(self.machine, self.data)
        self.assertEqual(restored.dispense(self.request()), failed)
        self.assertEqual(restored.settle_production('O').code, 'RELEASED')
        self.assertEqual(self.slot()['qty_ref'], 6)
        self.assert_balanced()

    def test_reusing_restock_id_with_different_payload_is_a_conflict(self):
        self.assertTrue(self.system.restock('R', [{'slot_id': 'A1', 'servings': 1}]).success)
        self.assertEqual(self.system.restock('R', [{'slot_id': 'A1', 'servings': 2}]).code, 'ORDER_CONFLICT')
        self.assertEqual(self.slot()['qty_ref'], 6)
        self.assert_balanced()

    def test_builder_rejects_fractional_physical_servings(self):
        self.data.adjust_stock(request_id='ODD', ingredient_id='I001', delta_qty=-1, operator='test', reason='odd')
        with self.assertRaises(ValueError):
            build_machine(self.data)

    def test_builder_refuses_to_reconstruct_uncertain_physical_state(self):
        self.reserve()
        with self.assertRaises(ValueError):
            build_machine(self.data)
        self.data.release_reservation('O')
        with patch.object(self.machine, 'restock', side_effect=TimeoutError('unconfirmed')):
            self.assertEqual(self.system.restock('R', [{'slot_id': 'A1', 'servings': 1}]).code, 'RESTOCK_PENDING')
        with self.assertRaises(ValueError):
            build_machine(self.data)

    def test_contradictory_success_result_does_not_release_or_deduct(self):
        self.reserve()
        invalid = m.DispenseResult(m.SUCCESS, (m.ConsumedItem('A1', 'I001', 1),), None, 'O')
        with patch.object(self.machine, 'get_dispense_result', return_value=invalid):
            self.assertEqual(self.system.settle_production('O').code, 'INVALID_MACHINE_RESULT')
        self.assertEqual(self.stock()['reserved_qty'], 30)
        self.assertEqual(self.stock()['stock_qty'], 150)

    def test_fault_resolution_restores_effective_availability(self):
        ticket = self.machine.report_fault('M01', 'JAM', 'A1')
        self.assertFalse(self.system.is_sellable('M01'))
        self.machine.resolve_ticket(ticket.ticket_id)
        self.assertTrue(self.system.is_sellable('M01'))

    def test_expired_request_releases_without_consuming(self):
        self.reserve()
        result = self.system.dispense(self.request(issued_at='2023-11-14T22:13:00Z'))
        self.assertEqual(result.status, m.DISPENSE_EXPIRED)
        self.assertEqual(self.system.settle_production('O').code, 'RELEASED')
        self.assertEqual(self.stock()['stock_qty'], 150)
        self.assert_balanced()
