"""Construct one shared, isolated course-demo application."""
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from time import time
from uuid import uuid4

from data_maintenance.service import DataMaintenanceService
from ingredient_service import IngredientService
from sales.sales import DemoPayment, SalesService
from .inventory import LiveIngredientCatalog
from .machine import MachineInventoryCoordinator, build_machine
from .sales import IngredientSalesAdapter, SalesInventoryAdapter


@dataclass
class DemoApplication:
    ingredients: object
    inventory: object
    raw_machine: object
    machine: object
    ingredient_port: object
    inventory_port: object
    payment: object
    sales: object
    session_id: str
    directory: Path
    _temporary: object

    def close(self):
        self._temporary.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def create_demo_application(*, initial_servings=10, capacity_servings=20, payment=None, clock=time):
    if type(initial_servings) is not int or initial_servings < 0:
        raise ValueError('initial_servings must be a non-negative integer')
    temporary = tempfile.TemporaryDirectory(prefix='beverage-app-')
    directory = Path(temporary.name)
    try:
        shutil.copytree(Path(__file__).resolve().parents[1] / 'ingredient_service/data', directory / 'ingredients')
        ingredients = IngredientService(directory / 'ingredients')
        inventory = DataMaintenanceService(directory / 'inventory.sqlite3', LiveIngredientCatalog(ingredients))
        seed = inventory.seed_inventory([
            {'ingredient_id': i.ingredient_id, 'display_name': i.name, 'unit': i.unit,
             'stock_qty': i.amount_per_serving * initial_servings,
             'safety_stock': i.amount_per_serving * 2, 'enabled': i.enabled}
            for i in inventory.catalog.all()
        ])
        if not seed.success:
            raise RuntimeError(seed.message)
        raw_machine = build_machine(inventory, capacity_servings=capacity_servings, clock=clock)
        machine = MachineInventoryCoordinator(raw_machine, inventory)
        ingredient_port = IngredientSalesAdapter(ingredients)
        session_id = 'anon-' + uuid4().hex
        inventory_port = SalesInventoryAdapter(inventory, machine, session_id, clock)
        payment = payment if payment is not None else DemoPayment()
        sales = SalesService(ingredient_port, inventory_port, machine, payment, clock=clock,
                             order_registered=inventory_port.bind_order, sale_completed=inventory_port.record_sale)
        return DemoApplication(ingredients, inventory, raw_machine, machine, ingredient_port,
                               inventory_port, payment, sales, session_id, directory, temporary)
    except Exception:
        temporary.cleanup()
        raise
