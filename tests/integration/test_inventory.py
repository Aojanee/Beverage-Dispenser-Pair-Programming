import copy
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from beverage_backend.inventory import (
    InventoryQueryError, LiveIngredientCatalog, RecommendationStockChecker,
    inventory_outcome, reservation_items,
)
from data_maintenance.errors import Code
from data_maintenance.models import OperationResult
from data_maintenance.service import DataMaintenanceService
from ingredient_service import IngredientService


class InventoryIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        config = self.path / 'ingredients'
        shutil.copytree(Path(__file__).parents[2] / 'ingredient_service' / 'data', config)
        self.ingredients = IngredientService(config)
        self.catalog = LiveIngredientCatalog(self.ingredients)
        self.inventory = DataMaintenanceService(self.path / 'inventory.sqlite3', self.catalog)
        seeded = self.inventory.seed_inventory([
            {'ingredient_id': i.ingredient_id, 'display_name': i.name, 'unit': i.unit,
             'stock_qty': i.amount_per_serving * 3, 'safety_stock': 0, 'enabled': i.enabled}
            for i in self.catalog.all()
        ])
        self.assertTrue(seeded.success)
        self.validation = self.ingredients.validate_recipe(drink_id='D001')
        self.items = reservation_items(self.validation)

    def reserve(self, order_id='ORDER', user_id='USER', items=None):
        return self.inventory.reserve_stock(order_id=order_id, user_id=user_id,
                                            items=self.items if items is None else items)

    def stock(self, ingredient_id='I001'):
        return self.inventory.get_available_stock(ingredient_id).data['item']

    def test_live_catalog_maps_current_version_without_independent_copy(self):
        self.assertEqual(self.catalog.get('I001').version, 1)
        self.ingredients.save_ingredient('I001', unit_price=400)
        self.assertEqual(self.catalog.get('I001').version, 2)
        self.assertIsNone(self.catalog.get('UNKNOWN'))
        self.assertEqual(len(self.catalog.all()), 5)

    def test_food_snapshot_reservation_settlement_and_ledger(self):
        self.assertEqual(self.items[1]['servings'], 3)
        self.assertEqual(self.items[1]['recipe_version'], 1)
        for expected in ('RESERVED', 'ALREADY_RESERVED'):
            result = self.reserve()
            self.assertEqual(result.code, expected)
            self.assertEqual(inventory_outcome(result, 'reserve', self.catalog).code, 'OK')
        self.assertEqual(self.stock()['reserved_qty'], 30)
        self.assertEqual(self.stock()['stock_qty'], 90)
        for expected in ('SETTLED', 'ALREADY_SETTLED'):
            result = self.inventory.settle_consumption(order_id='ORDER')
            self.assertEqual(result.code, expected)
            self.assertEqual(inventory_outcome(result, 'settle', self.catalog).code, 'OK')
        self.assertEqual(self.stock()['stock_qty'], 60)
        self.assertEqual(self.stock()['reserved_qty'], 0)
        rows = self.inventory.get_ledger(order_id='ORDER').data['items']
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row['before_qty'] + row['delta_qty'], row['after_qty'])

    def test_insufficient_stock_rolls_back_and_maps_named_shortage(self):
        self.inventory.adjust_stock(request_id='LESS-WATER', ingredient_id='I003',
                                    delta_qty=-50, operator='test', reason='shortage')
        result = self.reserve()
        self.assertEqual(result.code, Code.INSUFFICIENT_STOCK)
        outcome = inventory_outcome(result, 'reserve', self.catalog)
        self.assertEqual((outcome.shortages[0].name, outcome.shortages[0].amount), ('水', 50))
        self.assertEqual(self.stock()['reserved_qty'], 0)

    def test_cancellation_does_not_change_physical_stock(self):
        self.assertTrue(self.reserve().success)
        for expected in ('RELEASED', 'ALREADY_RELEASED'):
            result = self.inventory.release_reservation('ORDER')
            self.assertEqual(result.code, expected)
            self.assertEqual(inventory_outcome(result, 'release', self.catalog).code, expected)
        self.assertEqual(self.stock()['stock_qty'], 90)
        self.assertEqual(self.stock()['reserved_qty'], 0)

    def test_retry_after_disabling_catalog_still_returns_original_reservation(self):
        self.assertTrue(self.reserve().success)
        self.ingredients.save_ingredient('I001', enabled=False)
        self.assertEqual(self.reserve().code, Code.ALREADY_RESERVED)
        self.assertEqual(self.stock()['reserved_qty'], 30)
        self.assertEqual(self.reserve('NEW').code, Code.INGREDIENT_DISABLED)

    def test_reusing_order_for_different_user_is_a_conflict(self):
        self.assertTrue(self.reserve().success)
        self.assertEqual(self.reserve(user_id='OTHER').code, Code.ORDER_CONFLICT)
        self.assertEqual(self.inventory.get_reservation('ORDER').data['reservation']['user_id'], 'USER')

    def test_snapshot_generator_is_not_consumed_twice(self):
        self.assertEqual(self.reserve(items=(dict(item) for item in self.items)).code, Code.RESERVED)
        self.assertEqual(self.stock()['reserved_qty'], 30)

    def test_reseeding_cannot_erase_active_reservations(self):
        self.assertTrue(self.reserve().success)
        before = self.inventory.list_inventory().data['items']
        result = self.inventory.seed_inventory([
            {'ingredient_id': 'I001', 'display_name': '咖啡液', 'unit': 'ml',
             'stock_qty': 900, 'reserved_qty': 0},
        ], overwrite=True)
        self.assertFalse(result.success)
        self.assertEqual(result.code, Code.ORDER_CONFLICT)
        self.assertEqual(self.inventory.list_inventory().data['items'], before)

    def test_malformed_snapshot_returns_structured_error(self):
        for raw in (None, 1, 'not-an-object'):
            with self.subTest(raw=raw):
                self.assertEqual(self.inventory.check_stock([raw]).code, Code.INVALID_SNAPSHOT)
                self.assertEqual(self.reserve(items=[raw]).code, Code.INVALID_SNAPSHOT)
        self.assertEqual(self.stock()['reserved_qty'], 0)

    def test_recommendation_uses_real_available_stock_without_reserving(self):
        checker = RecommendationStockChecker(self.inventory)
        self.assertEqual(len(self.ingredients.recommend_recipe(stock_checker=checker)), 6)
        self.assertEqual(self.stock()['reserved_qty'], 0)
        self.assertTrue(self.reserve().success)
        self.assertEqual(self.ingredients.recommend_recipe(stock_checker=checker), [])
        self.assertEqual(self.stock()['reserved_qty'], 30)

    def test_inventory_disabled_rows_are_not_recommended(self):
        with self.inventory.db.transaction() as conn:
            conn.execute("UPDATE inventory SET enabled = 0 WHERE ingredient_id = 'I001'")
        self.assertEqual(self.inventory.check_stock(self.items).code, Code.INGREDIENT_DISABLED)
        checker = RecommendationStockChecker(self.inventory)
        self.assertEqual(self.ingredients.recommend_recipe(stock_checker=checker), [])

    def test_query_failures_are_not_reported_as_available(self):
        checker = RecommendationStockChecker(self.inventory)
        with patch.object(self.inventory, 'check_stock', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.ingredients.recommend_recipe(stock_checker=checker)
        with patch.object(self.inventory, 'check_stock', return_value=OperationResult(False, Code.SYSTEM_ERROR, 'db error')):
            with self.assertRaises(InventoryQueryError):
                self.ingredients.recommend_recipe(stock_checker=checker)

    def test_old_snapshot_uses_locked_serving_amount_and_future_version_fails(self):
        self.ingredients.save_ingredient('I001', amount_per_serving=15)
        self.assertEqual(self.catalog.get('I001').version, 2)
        self.assertTrue(self.reserve().success)
        self.assertEqual(self.stock()['reserved_qty'], 30)
        future = copy.deepcopy(self.items)
        future[0]['ingredient_version'] = 3
        self.assertEqual(self.reserve('FUTURE', items=future).code, Code.INVALID_SNAPSHOT)

    def test_snapshot_units_and_calculated_amount_cannot_be_silently_changed(self):
        wrong = copy.deepcopy(self.items)
        wrong[0]['unit'] = 'g'
        self.assertEqual(self.reserve(items=wrong).code, Code.UNIT_MISMATCH)
        validation = copy.deepcopy(self.validation)
        validation['items'][0]['amount'] = 1
        with self.assertRaises(ValueError):
            reservation_items(validation)

    def test_concurrent_real_food_snapshots_cannot_oversell(self):
        self.inventory.adjust_stock(request_id='ONE', ingredient_id='I001', delta_qty=-60,
                                    operator='test', reason='last serving')
        items = reservation_items(self.ingredients.validate_recipe([{'ingredient_id': 'I001', 'quantity': 1}]))
        barrier = threading.Barrier(2)
        def attempt(order_id):
            barrier.wait(timeout=5)
            return self.reserve(order_id, items=items)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, ['A', 'B']))
        self.assertEqual(sum(r.success for r in results), 1)
        self.assertEqual(self.stock()['available_qty'], 0)

    def test_success_mapping_rejects_wrong_operation_or_stock_flag(self):
        for result, operation in [
            (OperationResult(True, Code.SETTLED, '', stock_deducted=False), 'settle'),
            (OperationResult(True, Code.RELEASED, '', stock_deducted=True), 'release'),
            (OperationResult(True, Code.RESERVED, ''), 'settle'),
        ]:
            with self.subTest(operation=operation, code=result.code):
                self.assertEqual(inventory_outcome(result, operation, self.catalog).code,
                                 'INVALID_INVENTORY_RESULT')
