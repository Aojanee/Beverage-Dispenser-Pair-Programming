"""Bridge the existing sales interfaces to the team's real modules."""
import hashlib
import json
from datetime import datetime, timezone
from threading import RLock

from data_maintenance.errors import Code
from sales.sales import (
    Ingredient, InventoryResult, RecipeError, RecipeValidation, SalesError,
    Shortage, ValidatedItem,
)
from .inventory import inventory_outcome


class IngredientSalesAdapter:
    def __init__(self, ingredients):
        self.ingredients = ingredients

    def get_ingredients(self):
        return tuple(Ingredient(**{k: item[k] for k in (
            'ingredient_id', 'name', 'unit_price', 'amount_per_serving',
            'unit', 'enabled', 'ingredient_version',
        )}) for item in self.ingredients.get_ingredients())

    def validate_recipe(self, items):
        result = self.ingredients.validate_recipe([
            {'ingredient_id': i.ingredient_id, 'quantity': i.quantity} for i in items
        ])
        return RecipeValidation(
            result['valid'],
            tuple(ValidatedItem(**{k: i[k] for k in (
                'ingredient_id', 'quantity', 'amount_per_serving', 'unit', 'ingredient_version',
            )}) for i in result['items']),
            tuple(RecipeError(**e) for e in result['errors']),
            result['drink_id'], result['recipe_version'],
        )


class SalesInventoryAdapter:
    """Bind the immutable order before reserve; never invent a global guest."""
    def __init__(self, inventory, machine_coordinator, session_id, clock):
        self.inventory = inventory
        self.machine = machine_coordinator
        self.session_id = session_id
        self.clock = clock
        self._orders = {}
        self._lock = RLock()

    def bind_order(self, snapshot):
        with self._lock:
            recipe = sorted((i.ingredient_id, i.servings) for i in snapshot.items)
            drink_id = snapshot.drink_id or 'CUSTOM-' + hashlib.sha256(json.dumps(recipe).encode()).hexdigest()[:16]
            self._orders[snapshot.order_id] = {
                'snapshot': snapshot, 'user_id': snapshot.user_id or self.session_id,
                'drink_id': drink_id, 'sold_at': None,
            }

    def user_for_order(self, order_id):
        return self._orders[order_id]['user_id']

    def _convert(self, result, operation):
        outcome = inventory_outcome(result, operation, self.inventory.catalog)
        return InventoryResult(outcome.code, outcome.stock_deducted,
                               tuple(Shortage(s.ingredient_id, s.name, s.amount, s.unit) for s in outcome.shortages))

    def reserve(self, order_id, items):
        context = self._orders.get(order_id)
        if context is None or tuple(items) != context['snapshot'].items:
            return InventoryResult(Code.INVALID_SNAPSHOT, False)
        if any(type(i.amount_per_serving) is not int for i in items):
            return InventoryResult(Code.INVALID_SNAPSHOT, False)
        result = self.inventory.reserve_stock(
            order_id=order_id, user_id=context['user_id'], items=[
                {'ingredient_id': i.ingredient_id, 'servings': i.servings,
                 'amount_per_serving': i.amount_per_serving, 'unit': i.unit,
                 'ingredient_version': i.ingredient_version,
                 'recipe_version': context['snapshot'].recipe_version}
                for i in items
            ],
        )
        return self._convert(result, 'reserve')

    def check_stock(self, items):
        """Read availability before publishing an order; never reserve here."""
        if any(type(i.amount_per_serving) is not int for i in items):
            return InventoryResult(Code.INVALID_SNAPSHOT, False)
        result = self.inventory.check_stock([
            {'ingredient_id': i.ingredient_id, 'servings': i.servings,
             'amount_per_serving': i.amount_per_serving, 'unit': i.unit,
             'ingredient_version': i.ingredient_version, 'recipe_version': None}
            for i in items
        ])
        return self._convert(result, 'check')

    def settle(self, order_id):
        return self._convert(self.machine.settle_production(order_id), 'settle')

    def release_reservation(self, order_id):
        return self._convert(self.inventory.release_reservation(order_id), 'release')

    def record_sale(self, snapshot):
        with self._lock:
            context = self._orders[snapshot.order_id]
            if context['sold_at'] is None:
                context['sold_at'] = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
            result = self.inventory.record_completed_sale(
                order_id=snapshot.order_id, user_id=context['user_id'], drink_id=context['drink_id'],
                amount_cents=snapshot.payable_amount, sold_at=context['sold_at'],
            )
            if not result.success:
                if result.code == Code.ORDER_CONFLICT:
                    raise SalesError('SALE_FACT_CONFLICT', result.message)
                raise TimeoutError(f'{result.code}: {result.message}')
