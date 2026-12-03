"""食材与库存的适配；不实现支付、订单编排或设备控制。"""
from collections.abc import Mapping
from dataclasses import dataclass

from data_maintenance.errors import Code
from data_maintenance.models import CatalogIngredient, OperationResult
from ingredient_service import IngredientError


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must be a non-empty string')
    return value


def _positive(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f'{name} must be a positive integer')
    return value


class LiveIngredientCatalog:
    """Read the same IngredientService; never cache a second mutable catalog."""

    def __init__(self, ingredients):
        self.ingredients = ingredients

    @staticmethod
    def _convert(item):
        return CatalogIngredient.from_mapping({
            'ingredient_id': item['ingredient_id'],
            'name': item['name'],
            'unit': item['unit'],
            'amount_per_serving': item['amount_per_serving'],
            'version': item['ingredient_version'],
            'enabled': item['enabled'],
        })

    def get(self, ingredient_id):
        try:
            item = self.ingredients.get_ingredient(ingredient_id)
        except IngredientError:
            return None
        return self._convert(item)

    def all(self):
        return [self._convert(item) for item in self.ingredients.get_ingredients()]


def reservation_items(validation):
    """Map a successful food snapshot without recomputing it from new settings."""
    if not isinstance(validation, Mapping) or validation.get('valid') is not True:
        raise ValueError('a successful recipe validation is required')
    items = validation.get('items')
    if not isinstance(items, list) or not items:
        raise ValueError('validated items must be a non-empty list')
    version = validation.get('recipe_version')
    if version is not None:
        _positive(version, 'recipe_version')
    result = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError('each validated item must be an object')
        servings = _positive(item.get('quantity'), 'quantity')
        amount = _positive(item.get('amount_per_serving'), 'amount_per_serving')
        if 'amount' in item and (type(item['amount']) is not int or item['amount'] != servings * amount):
            raise ValueError('amount differs from the validated serving snapshot')
        result.append({
            'ingredient_id': _text(item.get('ingredient_id'), 'ingredient_id'),
            'servings': servings,
            'amount_per_serving': amount,
            'unit': _text(item.get('unit'), 'unit'),
            'ingredient_version': _positive(item.get('ingredient_version'), 'ingredient_version'),
            'recipe_version': version,
        })
    return result


class InventoryQueryError(RuntimeError):
    def __init__(self, result):
        super().__init__(result.message)
        self.code = result.code


class RecommendationStockChecker:
    """Read-only availability hint; a later reservation remains authoritative."""

    def __init__(self, inventory):
        self.inventory = inventory

    def __call__(self, required):
        if not isinstance(required, list) or not required:
            raise ValueError('required items must be a non-empty list')
        items = []
        for raw in required:
            if not isinstance(raw, Mapping):
                raise ValueError('each required item must be an object')
            ingredient_id = _text(raw.get('ingredient_id'), 'ingredient_id')
            current = self.inventory.catalog.get(ingredient_id)
            if current is None:
                return {'ok': False, 'code': Code.INGREDIENT_NOT_FOUND, 'shortages': []}
            amount = _positive(raw.get('amount'), 'amount')
            if amount % current.amount_per_serving:
                raise ValueError('required amount must contain whole servings')
            items.append({
                'ingredient_id': ingredient_id,
                'servings': amount // current.amount_per_serving,
                'amount_per_serving': current.amount_per_serving,
                'unit': _text(raw.get('unit'), 'unit'),
                'ingredient_version': current.version,
                'recipe_version': None,
            })
        result = self.inventory.check_stock(items)
        if result.code in {Code.SYSTEM_ERROR, Code.CONFLICT_RETRY}:
            raise InventoryQueryError(result)
        return {'ok': result.success, 'code': result.code,
                'shortages': result.data.get('shortages', [])}


@dataclass(frozen=True)
class Shortage:
    ingredient_id: str
    name: str
    amount: int
    unit: str


@dataclass(frozen=True)
class InventoryOutcome:
    code: str
    stock_deducted: bool
    shortages: tuple[Shortage, ...]
    raw_code: str


def inventory_outcome(result: OperationResult, operation: str, catalog) -> InventoryOutcome:
    """Map only the explicit success codes for the requested operation."""
    codes = {
        'check': {Code.OK},
        'reserve': {Code.RESERVED, Code.ALREADY_RESERVED},
        'settle': {Code.SETTLED, Code.ALREADY_SETTLED},
        'release': {Code.RELEASED, Code.ALREADY_RELEASED, Code.NO_ACTIVE_RESERVATION},
    }
    if operation not in codes:
        raise ValueError('unknown inventory operation')
    code = result.code
    if code in codes[operation]:
        valid = result.success and result.stock_deducted is (operation == 'settle')
        if not valid:
            code = 'INVALID_INVENTORY_RESULT'
        elif operation != 'release':
            code = 'OK'
    elif result.success:
        code = 'INVALID_INVENTORY_RESULT'
    shortages = []
    for raw in result.data.get('shortages', []):
        ingredient = catalog.get(raw['ingredient_id'])
        shortages.append(Shortage(raw['ingredient_id'], ingredient.name if ingredient else raw['ingredient_id'],
                                  raw['missing_amount'], raw['unit']))
    return InventoryOutcome(code, result.stock_deducted, tuple(shortages), result.code)
