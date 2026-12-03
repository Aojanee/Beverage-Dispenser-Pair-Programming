import unittest
import tempfile
import shutil
from pathlib import Path
from ingredient_service import IngredientService, IngredientError


class TestIngredientService(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        for file in (Path(__file__).parents[1] / 'data').glob('*.json'):
            shutil.copy(file, self.path)
        self.s = IngredientService(self.path)

    def test_catalog(self):
        self.assertEqual(self.s.get_ingredient('I002')['amount_per_serving'], 10)
        self.assertEqual(self.s.get_ingredient('I002')['unit'], 'ml')
        self.assertEqual(len(self.s.get_ingredients()), 5)

    def test_preset(self):
        r = self.s.validate_recipe(drink_id='D001')
        self.assertTrue(r['valid'])
        self.assertEqual(r['recipe_version'], 1)
        self.assertEqual(r['items'][1]['amount'], 150)
        self.assertEqual(r['items'][1]['quantity'], 3)

    def test_merge(self):
        r = self.s.validate_recipe([{'ingredient_id':'I001','quantity':1}]*2)
        self.assertTrue(r['valid'])
        self.assertEqual(r['items'][0]['amount'], 60)
        self.assertIsNone(r['recipe_version'])

    def test_invalid(self):
        for items in ([], [{'ingredient_id':'x','quantity':1}], [{'ingredient_id':'I001','quantity':True}], [{'ingredient_id':'I001','quantity':1.5}], [{'ingredient_id':'I002','quantity':1}], [{'ingredient_id':'I001','quantity':12}]):
            with self.subTest(items=items):
                self.assertFalse(self.s.validate_recipe(items)['valid'])

    def test_disabled(self):
        self.s.save_ingredient('I001', enabled=False)
        self.assertFalse(self.s.validate_recipe(drink_id='D001')['valid'])
        self.assertEqual(self.s.recommend_recipe(), [])

    def test_snapshot(self):
        before = self.s.validate_recipe(drink_id='D001')['items'][0]
        self.s.save_ingredient('I001', unit_price=400)
        after = self.s.validate_recipe(drink_id='D001')['items'][0]
        self.assertEqual((before['unit_price'],before['ingredient_version']), (300,1))
        self.assertEqual((after['unit_price'],after['ingredient_version']), (400,2))
        self.assertEqual(IngredientService(self.path).get_ingredient('I001')['unit_price'],400)

    def test_bad_update(self):
        for fields in ({'unit':'g'}, {'amount_per_serving':7}, {'unit_price':-1}, {'stock_qty':10}):
            with self.assertRaises(IngredientError):
                self.s.save_ingredient('I001', **fields)
        self.assertEqual(self.s.get_ingredient('I001')['ingredient_version'],1)

    def test_recipe_update(self):
        r = self.s.save_recipe('D001','美式',[{'ingredient_id':'I001','amount_per_cup':60}])
        self.assertEqual(r['recipe_version'],2)
        self.assertEqual(IngredientService(self.path).get_recipe('D001')['items'][0]['quantity'],2)

    def test_preset_mismatch(self):
        self.assertFalse(self.s.validate_recipe([{'ingredient_id':'I001','quantity':1}], 'D001')['valid'])

    def test_recommend(self):
        results = self.s.recommend_recipe([{'ingredient_id':'I001','quantity':1}])
        self.assertEqual(len(results),6)
        self.assertTrue(all(x['stock_status']=='UNKNOWN' for x in results))
        results = self.s.recommend_recipe(stock_checker=lambda items: {'ok': not any(i['ingredient_id']=='I002' for i in items)})
        self.assertEqual({r['drink_id'] for r in results},{'D001','D002','D005','D006'})

    def test_defensive_copy(self):
        self.s.get_ingredients()[0]['unit_price'] = 999
        self.assertEqual(self.s.get_ingredient('I001')['unit_price'],300)

    def test_new_ingredient(self):
        row = self.s.save_ingredient('I006',name='茶液',category='base',unit='ml',amount_per_serving=50,unit_price=200,enabled=True)
        self.assertEqual(row['ingredient_version'],1)
        self.assertEqual(len(self.s.get_ingredients()),6)


if __name__ == '__main__':
    unittest.main()
