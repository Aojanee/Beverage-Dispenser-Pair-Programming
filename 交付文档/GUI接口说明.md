# GUI后端接口说明

## 1. 接口形式与应用生命周期

当前提供同一Python进程内的对象方法，不提供统一销售HTTP/REST服务。`IntegratedGUIBackend`是供界面使用的后端端口，本身不启动窗口，也不依赖Tkinter。

```python
from beverage_backend.application import create_demo_application
from beverage_backend.gui_backend import IntegratedGUIBackend

app = create_demo_application()
backend = IntegratedGUIBackend(app)
try:
    order = backend.create_order("M01", {"I001": 2, "I003": 3})
    paid = backend.pay(order.order_id)
    print(paid.order_status, paid.payable_amount)
finally:
    app.close()
```

以上为控制台示例。GUI实际接入时，app必须存活到界面退出，不能每次点击新建实例，也不能构造backend后立即关闭app。每次应用创建临时食材副本和SQLite，初始化M01及每食材10份、容量20份；关闭清理运行数据。订单、支付和设备状态仍为内存数据。

原`GUI/backend.py`提供IngredientView、OrderView及SalesServiceBackend，IntegratedGUIBackend依赖此文件。源文件中“ingredient_provider可选”的历史注释与实际签名不同：三个构造参数均必需；优先直接使用IntegratedGUIBackend(app)。

## 2. 统一编号、金额和数量

| 食材ID | 名称 | 每份基础量 | 每份价格（分） |
|---|---|---:|---:|
| I001 | 咖啡液 | 30ml | 300 |
| I002 | 糖浆 | 10ml | 50 |
| I003 | 水 | 50ml | 0 |
| I004 | 奶粉 | 10g | 100 |
| I005 | 冰块 | 1个 | 0 |

机器ID为`M01`。金额使用整数分，600分展示为6.00元；订单传入数量为正整数份数，不能传ml或浮点数。数据库库存和缺料量按ml/g/个记录，份数乘每份基础量才是实际用量。

当前配方需至少一种base，液体不超过350ml、固体不超过50g、按个计不超过8个。是否有效以建单校验结果为准，界面预估不能代替后端校验或订单锁定金额。

## 3. 顾客接口

| 方法 | 输入 | 输出 |
|---|---|---|
| `backend.list_ingredients()` | 无 | IngredientView元组；合并当前价格、可用整数份数和enabled |
| `backend.machine_sellable(machine_id)` | 当前为`"M01"` | bool，检查机器可售状态，不保证某个配方库存 |
| `backend.create_order(machine_id, items)` | 例如`"M01", {"I001": 2, "I003": 3}` | 校验并预检查成功返回OrderView；异常不创建订单 |
| `backend.pay(order_id)` | 原订单号 | 先原子预留，再模拟支付/制饮/结算；返回OrderView |
| `backend.cancel_order(order_id)` | 原订单号 | 付款前取消并释放原有预留；返回OrderView |
| `backend.get_order_status(order_id)` | 原订单号 | 查询并推进未决交易；返回OrderView |
| `backend.recommend_available_recipes(machine_id='M01')` | 机器号 | 当前原料、货道和计量可满足的预设字典元组 |

返回对象是Python dataclass，可直接读属性；需要转字典时用`dataclasses.asdict()`。推荐结果本身为字典，读`recipe['drink_id']`、`recipe['name']`、`recipe['items']`。查询错误会抛出，不能伪装为空库存或库存充足。

创建先校验配方并锁定价格/用量快照，再做只读库存预检查和机器检查，通过后才登记订单；创建不预留、不扣款。不足、超时或查询失败不创建订单。付款仍原子预留，防止建单后库存变化造成超卖；付款返回对象也必须检查error_code与各状态。

### IngredientView字段

| 字段 | 类型与含义 |
|---|---|
| ingredient_id / name | str，编号及名称 |
| unit_price | int，每份价格，单位分 |
| unit | str，集成端口返回“份” |
| available_quantity | int，可用基础量换算为整数份，受机器实物份数限制 |
| enabled | bool，综合食材、库存、机器货道和计量匹配情况 |

显示库存不等于已占用库存，用户付款前仍可能变化。停用、故障、计量不匹配或补货未决时不得按可选处理。

### OrderView字段

| 字段 | 类型与含义 |
|---|---|
| order_id / machine_id | str，订单号和机器号；所有后续操作保留原订单号 |
| payable_amount | int，订单锁定金额，单位分 |
| order_status | str，整体交易状态 |
| payment_status | str，支付/退款状态 |
| production_status | str，实际制作状态 |
| inventory_status | str，预留、释放或结算状态 |
| error_code | str或None，异常或仍待确认的原因 |
| shortages | Shortage元组，各项含ingredient_id、name、amount、unit |

四类状态分别读取，不能仅根据库存settled判断制作成功。目录价格改变不会改变已创建订单的锁定价格。

## 4. 异常、缺料及推荐

业务异常为`sales.sales.SalesError`，含code、errors、shortages、recommendations、recommendation_error；`str(error)`可读取错误说明。

```python
from sales.sales import SalesError

try:
    order = backend.create_order("M01", {"I001": 1, "I003": 3})
except SalesError as error:
    if error.code == "INSUFFICIENT_STOCK":
        shortage_data = [(s.name, s.amount, s.unit) for s in error.shortages]
        suggested_recipes = error.recommendations
        suggestion_query_error = error.recommendation_error
    else:
        raise
```

| code或结果 | 含义与接入要求 |
|---|---|
| INSUFFICIENT_STOCK | 建单时表示未创建订单；显示缺料基础量，并按推荐字段给可做款式。付款时也可能返回原订单状态及此error_code，不能显示收款成功 |
| STOCK_CHECK_PENDING | 库存查询超时，本次未建单；不能当作库存充足 |
| INVALID_ITEMS / INVALID_RECIPE | 输入或配方不合法，读取errors |
| MACHINE_UNAVAILABLE | 设备当前不可售 |
| ORDER_NOT_FOUND | 当前后端实例找不到该订单；不能猜测已成功或自动补建 |
| SYSTEM_ERROR等其他错误 | 保留具体code，不能吞掉后显示交易成功 |

库存不足异常中的recommendations从全部预设筛选，不受失败购物车用量限制。空元组且无recommendation_error表示当前无可推荐预设；有recommendation_error表示推荐查询未成功，两者需要分别展示。直接调用app.sales不会自动附加适配器提供的推荐。

示例：实存水500ml、被其他订单预留400ml，新请求需要150ml，缺50ml，建单失败；推荐奶咖、香甜奶咖、冰奶咖、双份浓美式。见示例JSON的creation_insufficient_stock。

## 5. 状态与操作规则

| order_status或错误 | 含义及后续操作 |
|---|---|
| pending_payment | 待支付，可支付或取消；若付款返回缺料，保留原单提示失败 |
| payment_pending / paid | 支付、制作或结算待确认，查询原订单 |
| payment_failed_pending_release | 支付失败但库存释放尚待确认，继续查询 |
| cancel_pending | 取消待确认，查询原订单 |
| refund_pending | 全额模拟退款待确认，查询原订单 |
| completed | 正常完成；若error_code为SALE_RECORD_PENDING，统计仍待确认，可查询推进 |
| cancelled / payment_failed / refunded | 交易终态，可开始新订单 |
| inventory_exception | 库存冲突，保留记录并人工核对 |
| REFUND_FAILED | 退款失败，需人工核实，不能猜测重退 |

production_status：not_started、unknown、success、failed_no_consumption、partial_consumption。

payment_status：unpaid、processing、paid、failed、refund_pending、refunded。

inventory_status：not_reserved、reserving、reserved、settling、settled、releasing、released、error。

无消耗失败释放库存并全额模拟退款。部分出料按设备实际消耗结算，释放剩余预留，再全额模拟退款；已消耗库存不回补，退款订单不记完成购买。退款和扣库状态必须分开展示。

超时后调用get_order_status查询原订单，不重新创建交易或重复收费。设备见过PROCESSING后失联不能视为未出料；只有满足既定超时条件且从未见PROCESSING的持续NOT_FOUND才按未受理处理。实际界面需自行实现异步调用、防重复点击和查询呈现。

## 6. 预设饮品、维护与统计

| drink_id | 饮品 | 当前参考价（元） |
|---|---|---:|
| D001 | 美式咖啡 | 3.00 |
| D002 | 奶咖 | 5.00 |
| D003 | 冰甜美式 | 3.50 |
| D004 | 香甜奶咖 | 5.50 |
| D005 | 冰奶咖 | 5.00 |
| D006 | 双份浓美式 | 6.00 |

读取预设：`recipe = app.ingredients.get_recipe('D004')`。选择预设后可用`{item['ingredient_id']: item['quantity'] for item in recipe['items']}`转换为create_order需要的食材份数。创建方法没有drink_id、杯型、甜度或冰量参数；展示选择方式由GUI实现，最终金额以创建返回值为准。

维护或统计页面需要时，可调用以下共享后端方法：

| 方法 | 用途 |
|---|---|
| `app.inventory.list_inventory()` | 查询实存stock_qty、预留reserved_qty、可用available_qty和单位 |
| `app.inventory.get_ledger(order_id=order_id)` | 查询库存流水，业务结果在success/code/data中 |
| `app.inventory.get_user_summary(user_id=app.session_id)` | 当前匿名会话完成购买统计；只计正常完成，不计退款订单 |
| `app.machine.availability()` | M01设备及货道状态；此方法不传机器号 |
| `app.machine.restock(request_id, [{'slot_id': 'A1', 'servings': 2}], operator='manual')` | 咖啡货道A1补2份，两端协调同步；同请求号重试 |
| `app.machine.restock_status(request_id)` | 查询补货进度 |

不要分别调用原机器补货和数据库补货。原单模块HTTP接口不等同于完整集成接口，不保证同步团队库存。

## 7. 示例与运行边界

示例JSON包含initial（食材视图、六款可做预设、库存、设备及统计）和五个独立scenarios（正常、取消、无消耗失败、部分出料退款、建单不足）。JSON为真实方法输出的序列化快照，元组在JSON中变数组，订单号和时间会随重新生成改变，不可用于恢复运行交易。

原始食材和配方位于ingredient_service/data；演示应用从其副本初始化，不需要交付人工验收时的SQLite文件。基础6张业务表由schema.sql创建，第7张补货协调表由协调器创建；订单和支付没有完整持久化表。

当前范围为单进程、单机、模拟支付设备；关闭即清理临时数据，没有完整进程重启恢复或创建请求幂等键。若以后改为跨进程或网络服务，需要另行约定传输、创建幂等和恢复方案。成员6本次交付不包含新GUI实现。
