"""Three real modules, simulated equipment; no sales or payment."""
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from data_maintenance.service import DataMaintenanceService
from ingredient_service import IngredientService
from .inventory import LiveIngredientCatalog, reservation_items
from .machine import MachineInventoryCoordinator, build_machine


def main():
    food = IngredientService()
    with tempfile.TemporaryDirectory(prefix='beverage-machine-demo-') as directory:
        inventory = DataMaintenanceService(Path(directory) / 'stock.sqlite3', LiveIngredientCatalog(food))
        assert inventory.seed_inventory([
            {'ingredient_id': i.ingredient_id, 'display_name': i.name, 'unit': i.unit,
             'stock_qty': i.amount_per_serving * 6, 'safety_stock': i.amount_per_serving,
             'enabled': i.enabled} for i in inventory.catalog.all()
        ]).success
        machine = build_machine(inventory)
        system = MachineInventoryCoordinator(machine, inventory)
        outcomes = []
        for order_id, mode in [('NORMAL', 'SUCCESS'), ('PARTIAL', 'PARTIAL'), ('FAILED', 'FAIL')]:
            validation = food.validate_recipe(drink_id='D001')
            items = reservation_items(validation)
            assert inventory.reserve_stock(order_id=order_id, user_id='demo-user', items=items).success
            machine.plan_dispense(order_id, mode)
            result = system.dispense({
                'order_id': order_id, 'machineId': 'M01',
                'issuedAt': datetime.now(timezone.utc).isoformat(), 'maxDelaySeconds': 10,
                'items': [{'ingredient_id': i['ingredient_id'], 'servings': i['servings']} for i in items],
            })
            settled = system.settle_production(order_id)
            assert settled.success
            outcomes.append({'order_id': order_id, 'production': result.status,
                             'inventory': settled.code, 'consumed': [i.to_dict() for i in result.consumed]})
            for ticket in machine.list_tickets():
                if ticket['status'] != 'RESOLVED':
                    machine.resolve_ticket(ticket['ticket_id'], resolution='演示维修完成')
        restock_items = [{'slot_id': 'A1', 'servings': 2}, {'slot_id': 'A3', 'servings': 3}]
        restock = system.restock('DEMO-RESTOCK', restock_items)
        duplicate = system.restock('DEMO-RESTOCK', restock_items)
        assert restock.success and duplicate.code == 'ALREADY_APPLIED'
        stocks = inventory.list_inventory().data['items']
        by_id = {s['ingredient_id']: s for s in stocks}
        availability = system.availability()
        for slot in availability['slots']:
            assert by_id[slot['sku_id']]['stock_qty'] == slot['qty_ref'] * slot['amount_per_serving']
        print(json.dumps({
            'scope': '阶段3：真实食材/库存/机器模块，设备模拟；未接入销售、支付与退款',
            'orders': outcomes, 'restock': restock.code, 'repeat_restock': duplicate.code,
            'restock_state': system.restock_status('DEMO-RESTOCK')['state'],
            'availability': availability, 'inventory': stocks,
            'ledger': inventory.get_ledger().data['items'],
        }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
