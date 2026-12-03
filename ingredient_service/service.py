"""Ingredient master data, recipe validation and recommendation; no stock writes."""
import json
from pathlib import Path
from copy import deepcopy
from threading import RLock
import os
import tempfile


class IngredientError(ValueError):
    pass


def positive(value):
    return type(value) is int and value > 0


def require_identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise IngredientError('编号必须为非空字符串')


class IngredientService:
    # Demo rules, to be confirmed by the team. Never add ml, g and pieces together.
    LIMITS = {'ml': 350, 'g': 50, '个': 8}
    FIELDS = {'name', 'category', 'unit', 'amount_per_serving', 'unit_price', 'enabled'}

    def __init__(self, data_dir=None, stock_checker=None):
        self.path = Path(data_dir) if data_dir is not None else Path(__file__).parent / 'data'
        self._lock = RLock()
        self.stock_checker = stock_checker
        self._ingredients = self._load('ingredients.json', 'ingredient_id')
        self._recipes = self._load('recipes.json', 'drink_id')
        for row in self._ingredients.values():
            self._check_ingredient(row)
        for row in self._recipes.values():
            self._check_recipe(row, self._ingredients)

    def _load(self, filename, key):
        rows = json.loads((self.path / filename).read_text(encoding='utf-8'))
        if not isinstance(rows, list):
            raise IngredientError('配置必须为列表: ' + filename)
        result = {}
        for row in rows:
            if not isinstance(row, dict):
                raise IngredientError('配置条目必须为对象: ' + filename)
            identifier = row.get(key)
            require_identifier(identifier)
            if identifier in result:
                raise IngredientError('重复编号')
            result[identifier] = row
        return result

    def _save(self, filename, rows):
        # Atomic file replacement, single service instance is the configuration writer.
        fd, name = tempfile.mkstemp(dir=self.path, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(list(rows.values()), stream, ensure_ascii=False, indent=2)
                stream.write('\n')
            os.replace(name, self.path / filename)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    @classmethod
    def _check_ingredient(cls, row):
        if any(not isinstance(row.get(k), str) or not row[k].strip() for k in ('ingredient_id', 'name', 'category')):
            raise IngredientError('编号、名称、类别不能为空')
        if (not isinstance(row.get('unit'), str) or row['unit'] not in cls.LIMITS
                or not positive(row.get('amount_per_serving'))):
            raise IngredientError('非法单位或每份用量')
        if type(row.get('unit_price')) is not int or row['unit_price'] < 0:
            raise IngredientError('单价必须为非负整数分')
        if type(row.get('enabled')) is not bool or not positive(row.get('ingredient_version')):
            raise IngredientError('非法启用状态或版本号')

    @staticmethod
    def _check_recipe(row, ingredients):
        if any(not isinstance(row.get(k), str) or not row[k].strip() for k in ('drink_id', 'name')) or not positive(row.get('recipe_version')):
            raise IngredientError('非法配方编号、名称或版本')
        if not isinstance(row.get('items'), list) or not row['items']:
            raise IngredientError('配方不能为空')
        seen = set()
        for item in row['items']:
            if not isinstance(item, dict):
                raise IngredientError('配方条目必须为对象')
            iid, amount = item.get('ingredient_id'), item.get('amount_per_cup')
            require_identifier(iid)
            if iid not in ingredients or iid in seen or not positive(amount):
                raise IngredientError('配方食材未知、重复或用量非法')
            if amount % ingredients[iid]['amount_per_serving']:
                raise IngredientError('配方用量必须是每份用量的整数倍')
            seen.add(iid)

    def get_ingredients(self, enabled_only=False):
        with self._lock:
            return deepcopy([v for v in self._ingredients.values() if v['enabled'] or not enabled_only])

    def get_ingredient(self, ingredient_id):
        require_identifier(ingredient_id)
        with self._lock:
            if ingredient_id not in self._ingredients:
                raise IngredientError('未知食材: ' + str(ingredient_id))
            return deepcopy(self._ingredients[ingredient_id])

    def save_ingredient(self, ingredient_id, **fields):
        """Add/update master data. Unit changes require coordinated stock migration (not supported)."""
        require_identifier(ingredient_id)
        with self._lock:
            if set(fields) - self.FIELDS:
                raise IngredientError('不允许修改的字段')
            old = self._ingredients.get(ingredient_id)
            if old and 'unit' in fields and fields['unit'] != old['unit']:
                raise IngredientError('禁止直接修改库存基础单位')
            row = {**(old or {}), **fields, 'ingredient_id': ingredient_id,
                   'ingredient_version': old['ingredient_version'] + 1 if old else 1}
            self._check_ingredient(row)
            if old and all(row[k] == old[k] for k in self.FIELDS):
                return deepcopy(old)
            updated = {**self._ingredients, ingredient_id: row}
            for recipe in self._recipes.values():
                self._check_recipe(recipe, updated)
            self._save('ingredients.json', updated)
            self._ingredients = updated
            return deepcopy(row)

    def save_recipe(self, drink_id, name, items):
        require_identifier(drink_id)
        with self._lock:
            old = self._recipes.get(drink_id)
            row = {'drink_id': drink_id, 'name': name, 'items': deepcopy(items),
                   'recipe_version': old['recipe_version'] + 1 if old else 1}
            self._check_recipe(row, self._ingredients)
            if old and old['name'] == name and old['items'] == items:
                return self.get_recipe(drink_id)
            updated = {**self._recipes, drink_id: row}
            self._save('recipes.json', updated)
            self._recipes = updated
            return self.get_recipe(drink_id)

    def get_recipe(self, drink_id):
        require_identifier(drink_id)
        with self._lock:
            if drink_id not in self._recipes:
                raise IngredientError('未知饮品: ' + str(drink_id))
            row = deepcopy(self._recipes[drink_id])
            for item in row['items']:
                ing = self._ingredients[item['ingredient_id']]
                item.update(unit=ing['unit'], enabled=ing['enabled'],
                            quantity=item['amount_per_cup'] // ing['amount_per_serving'],
                            ingredient_version=ing['ingredient_version'])
            return row

    def validate_recipe(self, items=None, drink_id=None):
        """Validate one cup. Pass drink_id for preset, items for custom; both must match if provided."""
        with self._lock:
            errors = []
            def error(code, message, iid=None):
                errors.append({'ingredient_id': iid, 'code': code, 'message': message})
            recipe = None
            if drink_id is not None:
                try:
                    recipe = self.get_recipe(drink_id)
                except (IngredientError, TypeError):
                    error('UNKNOWN_DRINK', '饮品不存在')
            if items is None and recipe:
                items = recipe['items']
            merged = {}
            if not isinstance(items, list) or not items:
                error('EMPTY_RECIPE', '请选择食材')
            else:
                for item in items:
                    if not isinstance(item, dict) or not isinstance(item.get('ingredient_id'), str):
                        error('INVALID_ITEM', '食材条目格式错误')
                        continue
                    iid, qty = item['ingredient_id'], item.get('quantity')
                    if iid not in self._ingredients:
                        error('UNKNOWN_INGREDIENT', '食材不存在', iid)
                    elif not self._ingredients[iid]['enabled']:
                        error('DISABLED_INGREDIENT', '食材已停用', iid)
                    elif not positive(qty):
                        error('INVALID_QUANTITY', '份数必须为正整数', iid)
                    else:
                        merged[iid] = merged.get(iid, 0) + qty
            if recipe and merged != {i['ingredient_id']: i['quantity'] for i in recipe['items']}:
                error('PRESET_MISMATCH', '所选食材与预设配方不一致，请改用自定义配方')
            snapshots = []
            totals = {u: 0 for u in self.LIMITS}
            for iid, qty in merged.items():
                ing = self._ingredients[iid]
                amount = qty * ing['amount_per_serving']
                totals[ing['unit']] += amount
                snapshots.append({k: ing[k] for k in ('ingredient_id', 'amount_per_serving', 'unit', 'ingredient_version', 'unit_price')} | {'quantity': qty, 'amount': amount})
            if merged and not any(self._ingredients[i]['category'] == 'base' for i in merged):
                error('MISSING_BASE', '至少选择一种饮品基底')
            for unit, total in totals.items():
                if total > self.LIMITS[unit]:
                    error('AMOUNT_LIMIT', f'{unit} 类食材总用量超过 {self.LIMITS[unit]}')
            return {'valid': not errors, 'errors': errors, 'items': snapshots if not errors else [],
                    'drink_id': drink_id, 'recipe_version': recipe['recipe_version'] if recipe else None}

    def recommend_recipe(self, items=None, stock_checker=None):
        """Recommend presets containing selected quantities. Optional read-only check_stock callback."""
        with self._lock:
            selected = {}
            for item in ([] if items is None else items):
                if not isinstance(item, dict) or not isinstance(item.get('ingredient_id'), str) or not positive(item.get('quantity')):
                    raise IngredientError('推荐输入格式错误')
                iid = item['ingredient_id']
                ing = self.get_ingredient(iid)
                if not ing['enabled']:
                    raise IngredientError('食材已停用')
                selected[iid] = selected.get(iid, 0) + item['quantity']
            result = []
            checker = stock_checker if stock_checker is not None else self.stock_checker
            for did in self._recipes:
                validation = self.validate_recipe(drink_id=did)
                if not validation['valid']:
                    continue
                qty = {i['ingredient_id']: i['quantity'] for i in validation['items']}
                if any(qty.get(i, 0) < n for i, n in selected.items()):
                    continue
                status = 'UNKNOWN'
                if checker is not None:
                    required = [{k: i[k] for k in ('ingredient_id', 'amount', 'unit')} for i in validation['items']]
                    checked = checker(required)
                    if not checked['ok']:
                        continue
                    status = 'AVAILABLE_AT_CHECK'
                result.append({'drink_id': did, 'name': self._recipes[did]['name'],
                               'recipe_version': validation['recipe_version'], 'items': validation['items'],
                               'stock_status': status, 'additional_servings': sum(qty.values()) - sum(selected.values())})
            return sorted(result, key=lambda r: (r['additional_servings'], r['drink_id']))

    recommend_recipes = recommend_recipe
