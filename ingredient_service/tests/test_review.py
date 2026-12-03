"""Stage 1 review: malformed inputs, configuration safety and public contracts."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ingredient_service import IngredientError, IngredientService


class TestIngredientReview(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        for source in (Path(__file__).parents[1] / 'data').glob('*.json'):
            shutil.copy(source, self.path)
        self.service = IngredientService(self.path)

    def configuration(self):
        return {p.name: p.read_bytes() for p in self.path.glob('*.json')}

    def test_malformed_recipe_items_are_domain_errors_and_do_not_write(self):
        before = self.configuration()
        old_recipe = self.service.get_recipe('D001')
        for items in ([None], [[]], [{'ingredient_id': [], 'amount_per_cup': 30}]):
            with self.subTest(items=items), self.assertRaises(IngredientError):
                self.service.save_recipe('D001', '非法配方', items)
        self.assertEqual(self.configuration(), before)
        self.assertEqual(self.service.get_recipe('D001'), old_recipe)

    def test_non_string_ids_are_domain_errors(self):
        calls = [
            lambda: self.service.get_ingredient([]),
            lambda: self.service.get_recipe({}),
            lambda: self.service.save_ingredient([], unit_price=100),
            lambda: self.service.save_recipe([], '非法编号', [
                {'ingredient_id': 'I001', 'amount_per_cup': 30},
            ]),
        ]
        before = self.configuration()
        for index, call in enumerate(calls):
            with self.subTest(call=index), self.assertRaises(IngredientError):
                call()
        self.assertEqual(self.configuration(), before)

    def test_malformed_configuration_is_a_domain_error(self):
        target = self.path / 'ingredients.json'
        for rows in ({}, [None], [{}], [{'ingredient_id': []}]):
            with self.subTest(rows=rows):
                target.write_text(json.dumps(rows), encoding='utf-8')
                with self.assertRaises(IngredientError):
                    IngredientService(self.path)

    def test_noop_updates_preserve_versions_and_files(self):
        before = self.configuration()
        ingredient = self.service.get_ingredient('I001')
        recipe = self.service.get_recipe('D001')
        saved_ingredient = self.service.save_ingredient('I001', unit_price=ingredient['unit_price'])
        raw_items = [
            {'ingredient_id': item['ingredient_id'], 'amount_per_cup': item['amount_per_cup']}
            for item in recipe['items']
        ]
        saved_recipe = self.service.save_recipe('D001', recipe['name'], raw_items)
        self.assertEqual(saved_ingredient['ingredient_version'], ingredient['ingredient_version'])
        self.assertEqual(saved_recipe['recipe_version'], recipe['recipe_version'])
        self.assertEqual(self.configuration(), before)

    def test_new_ingredient_rejects_non_string_units_without_writes(self):
        before = self.configuration()
        for unit in ([], {}):
            with self.subTest(unit=unit), self.assertRaises(IngredientError):
                self.service.save_ingredient(
                    'I006', name='茶液', category='base', unit=unit,
                    amount_per_serving=50, unit_price=200, enabled=True,
                )
        self.assertEqual(self.configuration(), before)
        self.assertEqual(len(self.service.get_ingredients()), 5)

    def test_stock_query_failure_is_not_reported_as_available(self):
        def unavailable(_items):
            raise TimeoutError('库存查询超时')

        before = self.configuration()
        with self.assertRaises(TimeoutError):
            self.service.recommend_recipe(stock_checker=unavailable)
        self.assertEqual(self.configuration(), before)

    def test_returned_recipe_and_snapshot_cannot_modify_service(self):
        recipe = self.service.get_recipe('D001')
        snapshot = self.service.validate_recipe(drink_id='D001')
        recipe['items'][0]['amount_per_cup'] = 999
        snapshot['items'][0]['unit_price'] = 999
        snapshot['items'].clear()
        current = self.service.validate_recipe(drink_id='D001')
        self.assertTrue(current['valid'])
        self.assertEqual(current['items'][0]['amount'], 30)
        self.assertEqual(current['items'][0]['unit_price'], 300)

    def test_limits_are_applied_per_unit_without_mixing_units(self):
        items = [
            {'ingredient_id': 'I001', 'quantity': 1},
            {'ingredient_id': 'I003', 'quantity': 6},
            {'ingredient_id': 'I004', 'quantity': 5},
            {'ingredient_id': 'I005', 'quantity': 8},
        ]
        self.assertTrue(self.service.validate_recipe(items)['valid'])
        for index, quantity in [(1, 7), (2, 6), (3, 9)]:
            with self.subTest(index=index):
                invalid = [dict(item) for item in items]
                invalid[index]['quantity'] = quantity
                result = self.service.validate_recipe(invalid)
                self.assertFalse(result['valid'])
                self.assertIn('AMOUNT_LIMIT', {e['code'] for e in result['errors']})

    def test_failed_atomic_save_preserves_memory_and_file(self):
        before = self.configuration()
        ingredient = self.service.get_ingredient('I001')
        with patch('ingredient_service.service.os.replace', side_effect=OSError('写入失败')):
            with self.assertRaises(OSError):
                self.service.save_ingredient('I001', unit_price=400)
        self.assertEqual(self.service.get_ingredient('I001'), ingredient)
        self.assertEqual(self.configuration(), before)
        self.assertEqual(list(self.path.glob('*.tmp')), [])
