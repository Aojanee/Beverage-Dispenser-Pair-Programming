"""Read-only GUI projection of the shared real application."""
from GUI.backend import IngredientView, SalesServiceBackend
from sales.sales import SalesError
from .inventory import RecommendationStockChecker


class IntegratedGUIBackend(SalesServiceBackend):
    def __init__(self, application):
        self.application = application
        super().__init__(application.sales, application.ingredient_port, application.machine)

    def create_order(self, machine_id, items):
        try:
            return super().create_order(machine_id, items)
        except SalesError as exc:
            if exc.code == 'INSUFFICIENT_STOCK':
                try:
                    exc.recommendations = self.recommend_available_recipes(machine_id)
                except Exception as error:
                    # Optional suggestions must not hide the original shortage.
                    exc.recommendation_error = str(error) or type(error).__name__
            raise

    def recommend_available_recipes(self, machine_id='M01'):
        """Suggest any feasible preset, independent of the failed cart."""
        if not self.machine_sellable(machine_id):
            return ()
        available = {i.ingredient_id: i for i in self.list_ingredients()}
        recipes = self.application.ingredients.recommend_recipe(
            stock_checker=RecommendationStockChecker(self.application.inventory))
        return tuple(recipe for recipe in recipes if all(
            item['ingredient_id'] in available
            and available[item['ingredient_id']].enabled
            and available[item['ingredient_id']].available_quantity >= item['quantity']
            for item in recipe['items']))

    def list_ingredients(self):
        result = self.application.inventory.list_inventory()
        if not result.success:
            raise RuntimeError(f'{result.code}: {result.message}')
        stock = {item['ingredient_id']: item for item in result.data['items']}
        availability = self.application.machine.availability()
        slots = {item['sku_id']: item for item in availability['slots']}
        views = []
        for ingredient in self.ingredient_provider.get_ingredients():
            row = stock.get(ingredient.ingredient_id)
            slot = slots.get(ingredient.ingredient_id)
            available = (min(row['available_qty'] // ingredient.amount_per_serving, slot['qty_ref'])
                         if row and slot else 0)
            enabled = bool(ingredient.enabled and row and row['enabled'] and slot and slot['sellable']
                           and availability['sellable'] and not availability['restock_pending']
                           and slot['amount_per_serving'] == ingredient.amount_per_serving
                           and slot['unit'] == ingredient.unit and row['unit'] == ingredient.unit)
            views.append(IngredientView(ingredient.ingredient_id, ingredient.name,
                                        ingredient.unit_price, '份', available, enabled))
        return tuple(views)
