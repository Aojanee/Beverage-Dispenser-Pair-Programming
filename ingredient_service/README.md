# 自动饮料机：第3组件 食材端

负责食材主数据、饮品配方、合法性校验及搭配推荐。销售端负责总价计算、订单及支付；数据维护端负责库存查询、预留、扣减和释放。食材端不维护 stock_qty，也不控制真实制饮。

## 当前预设饮品（2026-12-03）

| 编号 | 饮品 | 每杯配料 | 当前参考价 |
|---|---|---|---:|
| D001 | 美式咖啡 | 咖啡液30ml、水150ml | ¥3.00 |
| D002 | 奶咖 | 咖啡液30ml、水100ml、奶粉20g | ¥5.00 |
| D003 | 冰甜美式 | 咖啡液30ml、糖浆10ml、水150ml、冰块3个 | ¥3.50 |
| D004 | 香甜奶咖 | 咖啡液30ml、水100ml、奶粉20g、糖浆10ml | ¥5.50 |
| D005 | 冰奶咖 | 咖啡液30ml、水100ml、奶粉20g、冰块3个 | ¥5.00 |
| D006 | 双份浓美式 | 咖啡液60ml、水100ml | ¥6.00 |

配方保存在`data/recipes.json`，价格由当前每份单价计算，最终以订单快照为准。D004至D006按用户本轮确认新增，原三款及其版本保留；六款均可通过食材接口查询、校验及推荐。现有GUI仍按食材份数组合下单。

## 运行与提交

Python 3.10+，仅标准库。将本目录放到团队仓库根目录，执行：

```bash
python -m ingredient_service.demo
python -m unittest discover -s ingredient_service/tests -v
```

`data/ingredients.json` 和 `data/recipes.json` 为模拟配置，编号及计量单位与此前数据维护示例 I001–I005 一致，但未与团队实际仓库核对。默认读取本目录配置；正式环境使用团队统一配置路径及单一配置写入实例。Demo 不修改配置。测试在临时目录运行。

## 接口契约（本地 Python 方法）

| 接口 | 说明 |
|---|---|
| get_ingredients(enabled_only=False) | 返回食材列表，默认包含停用食材 |
| get_ingredient(ingredient_id) | 单种食材主数据 |
| get_recipe(drink_id) | 完整预设配方：drink_id、name、recipe_version、items；各条目含 ingredient_id、amount_per_cup、unit、quantity、enabled、ingredient_version |
| validate_recipe(items=None, drink_id=None) | 单杯配方校验，返回 valid、errors、items、drink_id、recipe_version |
| recommend_recipe(items=None, stock_checker=None) | 根据已选份数推荐预设配方；可接入库存查询 |
| save_ingredient(ingredient_id, **fields) | 新增或修改主数据，变更后 ingredient_version 递增；停用通过 enabled=False |
| save_recipe(drink_id, name, items) | 新增或修改预设配方，变更后 recipe_version 递增 |

查询未知编号、配置修改非法时抛出 IngredientError；配方校验失败返回具体错误，不抛出常规业务错误。错误结构为 ingredient_id、code、message，可直接交 GUI。外部库存查询异常不吞掉，由调用方处理。

### 数据规范

食材字段：ingredient_id、name、category、unit、amount_per_serving、unit_price、enabled、ingredient_version。金额为整数分；液体 ml、固体 g、不可拆分食材 个，数量为正整数。同种食材单位不可直接修改，单位迁移需要跨模块协商。份数 quantity × amount_per_serving = amount（库存基础单位）。预设配方 amount_per_cup 必须可整除每份用量；不兼容的配置更新会被拒绝。版本初始为1，实际配置变化才递增；配方版本跟踪配方自身修改，食材版本独立跟踪食材配置修改。订单保留两者及实际用量快照，不要求历史版本查询。

### 销售端调用示例

```python
from ingredient_service import IngredientService
s = IngredientService()
items = [{'ingredient_id': 'I001', 'quantity': 2},
         {'ingredient_id': 'I002', 'quantity': 1}]
result = s.validate_recipe(items)
if result['valid']:
    snapshot = result['items']
    total_price = sum(x['quantity'] * x['unit_price'] for x in snapshot)
    # 保存 snapshot、drink_id、recipe_version、total_price 至订单
    # stock.reserve_stock(order_id, snapshot, user_id=user_id,
    #                     drink_id=result['drink_id'], recipe_version=result['recipe_version'])
```

校验成功返回示例：

```json
{"valid":true,"errors":[],"items":[{"ingredient_id":"I001","quantity":2,"amount_per_serving":30,"unit":"ml","ingredient_version":1,"unit_price":300,"amount":60},{"ingredient_id":"I002","quantity":1,"amount_per_serving":10,"unit":"ml","ingredient_version":1,"unit_price":50,"amount":10}],"drink_id":null,"recipe_version":null}
```

预设配方调用 `s.validate_recipe(drink_id='D001')`；如果同时传入 items，必须与预设配方份数一致，否则应按自定义配方重新校验。自定义配方 drink_id 和 recipe_version 均为 null。多杯订单需由销售端按杯校验并按杯数汇总预留，不将多杯清单直接当成单杯校验。总价由销售端基于校验快照计算，不使用早期目录查询的旧价格。

### 数据维护端与推荐

```python
recipe = s.get_recipe('D001')
required = [{'ingredient_id': x['ingredient_id'], 'amount': x['amount_per_cup'],
             'unit': x['unit']} for x in recipe['items']]
# stock.check_stock(required)
# s.recommend_recipe(items, stock_checker=stock.check_stock)
```

回调输入实际用量清单，返回含布尔字段 ok 的字典，数据维护端可附加 shortages。没有接入库存服务时推荐标记 UNKNOWN，不声称库存充足；接入时只推荐查询当时库存充足的饮品，最终可购买性以销售端预留结果为准。推荐按补充份数升序、drink_id 排序。

## MVP 规则及限制

规则示例：至少一种基底，液体合计不超过350 ml、粉末不超过50 g、按个食材不超过8个；这些为演示阈值，并非真实饮品容量模型或团队已确认规则。不将不同单位直接相加。不实现实际制饮、库存写入、付款、复杂推荐模型或多进程配置并发写入。新增食材后需要数据维护端同步初始化库存。真实制饮归属仍需团队确认。人工审查、团队接口联调尚待完成。

`test_output.txt` 和 `demo_output.txt` 为本次实际运行结果；`DESIGN.md` 记录六项活动的设计演进。
