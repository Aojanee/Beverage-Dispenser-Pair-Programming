import json
from .service import IngredientService


def show(title, data):
    print('\n' + title)
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main():
    service = IngredientService()
    show('食材目录', service.get_ingredients())
    show('美式配方', service.get_recipe('D001'))
    show('预设配方校验与订单快照', service.validate_recipe(drink_id='D001'))
    show('非法搭配', service.validate_recipe([{'ingredient_id': 'I002', 'quantity': 1}]))
    demo_stock = {'I001': 300, 'I002': 0, 'I003': 500, 'I004': 200, 'I005': 20}
    def check_stock(items):
        return {'ok': all(demo_stock.get(i['ingredient_id'], 0) >= i['amount'] for i in items)}
    show('推荐（模拟糖浆不足，由外部库存查询回调过滤）', service.recommend_recipe([{'ingredient_id': 'I001', 'quantity': 1}], check_stock))


if __name__ == '__main__':
    main()
