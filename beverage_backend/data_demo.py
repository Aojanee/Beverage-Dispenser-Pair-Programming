"""Run the real ingredient/inventory composition in a fresh temporary database."""
import json
import tempfile
from pathlib import Path

from data_maintenance.service import DataMaintenanceService
from ingredient_service import IngredientService
from .inventory import LiveIngredientCatalog, RecommendationStockChecker, inventory_outcome, reservation_items


def main():
    ingredients = IngredientService()
    catalog = LiveIngredientCatalog(ingredients)
    with tempfile.TemporaryDirectory(prefix='beverage-integrated-inventory-') as directory:
        inventory = DataMaintenanceService(Path(directory) / 'demo.sqlite3', catalog)
        seeded = inventory.seed_inventory([
            {'ingredient_id': item.ingredient_id, 'display_name': item.name, 'unit': item.unit,
             'stock_qty': item.amount_per_serving * 10,
             'safety_stock': item.amount_per_serving * 2, 'enabled': item.enabled}
            for item in catalog.all()
        ])
        assert seeded.success, seeded.message
        validation = ingredients.validate_recipe(drink_id='D001')
        items = reservation_items(validation)
        reserved = inventory.reserve_stock(order_id='STAGE2-SETTLE', user_id='demo-user', items=items)
        assert inventory_outcome(reserved, 'reserve', catalog).code == 'OK'
        duplicate = inventory.reserve_stock(order_id='STAGE2-SETTLE', user_id='demo-user', items=items)
        assert duplicate.code == 'ALREADY_RESERVED'
        settled = inventory.settle_consumption(order_id='STAGE2-SETTLE')
        assert inventory_outcome(settled, 'settle', catalog).code == 'OK'
        assert inventory.reserve_stock(order_id='STAGE2-CANCEL', user_id='demo-user', items=items).success
        cancelled = inventory.release_reservation('STAGE2-CANCEL')
        assert cancelled.code == 'RELEASED'
        recommendations = ingredients.recommend_recipe(stock_checker=RecommendationStockChecker(inventory))
        print(json.dumps({
            'scope': '阶段2：真实食材与库存；没有支付或设备制作',
            'preset': validation['drink_id'], 'snapshot': items,
            'reserve': reserved.code, 'repeat_reserve': duplicate.code,
            'settle': settled.code, 'cancel_release': cancelled.code,
            'inventory': inventory.list_inventory().data['items'],
            'ledger': inventory.get_ledger(order_id='STAGE2-SETTLE').data,
            'recommendations': [r['drink_id'] for r in recommendations],
        }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
