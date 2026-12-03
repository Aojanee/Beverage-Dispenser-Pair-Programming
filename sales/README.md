# 自动饮料机销售端交接

阶段4集成补充：从仓库根目录运行`python -m beverage_backend.sales_demo`，以真实食材、库存、机器和销售模块联调。新增注册订单/销售完成的可选回调，传递用户和配方快照并记录销售事实；默认订单仍为内存，Demo支付和设备均为模拟。

用户已明确选择：部分出料按实际消耗结算，释放余量后自动模拟全额退款，不回补已经消耗的食材，也不将退款订单计入完成购买统计。制作结果未知时仍保留原单查询；统计写入响应丢失使用固定sold_at重试。

新增`payment_failed_pending_release`状态表示支付失败但预留释放尚未确认，不应作为允许清空订单的终态。`SALE_RECORD_PENDING`表示交易已履约、统计仍待重试，不重复收费或出杯。

`sales.py` 负责订单、计价、收款、制饮请求、付款前取消和全额退款。第六模块可以从下文提取公共数据结构。代码使用 Python 3.9 或更新版本，仅依赖标准库。

## 销售端入口

| 调用 | 输入 | 返回与行为 |
| --- | --- | --- |
| `create_order(machine_id, items, user_id=None)` | 字符串机器编号和 `RecipeItem(ingredient_id, quantity)` 清单 | 校验配方并只读预检查可用库存，通过后检查机器可售，才生成订单并锁定整数分金额和配方快照；不足或查询异常不建单 |
| `pay(order_id)` | 订单号 | 预留成功后收款。确认收款后提交一次制作请求，并根据返回结果更新订单 |
| `cancel_order(order_id)` | 订单号 | 付款前取消。存在预留时先释放，成功后标记 `cancelled` |
| `get_order_status(order_id)` | 订单号 | 返回当前 `OrderStatus`，推进待确认的结果查询或库存结算 |
| `reserve_order(order_id)` | 订单号 | 可在 Demo 中提前预留，以演示「已有预留时取消」。`pay` 会复用已有预留 |
| `get_order_snapshot(order_id)` | 订单号 | 返回只读订单快照，便于第六模块核对字段 |

GUI 从创建结果读取 `order_id` 和 `payable_amount`。付款、取消和状态查询传同一个 `order_id`，付款金额由销售端从快照读取。制作接口同步返回结果时，`pay` 可能直接返回完成或退款状态。付款请求超时后，GUI 可以通过状态查询获取结果。

### 状态字段

| 字段和值 | GUI 或调用方用途 |
| --- | --- |
| `production_status = "unknown"` | 显示「制作结果待确认」，继续按原订单查询 |
| `order_status = "cancel_pending"` / `"cancelled"` | 分别表示正在释放预留和已取消 |
| `payment_status = "refund_pending"` / `"refunded"` | 分别显示「退款中」和「已退款」。如退款服务确认失败，`error_code = "REFUND_FAILED"` |
| `order_status = "completed"` | 出杯成功，且台账确认扣库 |
| `order_status = "inventory_exception"` | 库存操作结果需核查。出杯成功时仍可通过 `production_status = "success"` 确认饮料已出杯 |
| `error_code = "INSUFFICIENT_STOCK"` | 从 `shortages` 读取食材名称、缺量和单位，提示顾客返回选料 |

创建订单遇到库存不足、库存查询未确认、无效配方、设备不可售或规格变化，会抛出 `SalesError`。GUI 可从 `code` 读取原因，无效配方明细在 `errors`，库存不足明细在 `shortages`。集成GUI后端会为不足错误附加`recommendations`（当前能做的预设配方）或`recommendation_error`（推荐查询失败）。预检查不占库，付款前仍须原子预留；建单后库存被其他订单占用时，付款被拒绝且不收费。

## 模块间的数据

### 食材和库存

- `InventoryPort.check_stock(items)`是建单前的只读查询，成功必须返回`InventoryResult("OK", stock_deducted=False)`；不足返回`INSUFFICIENT_STOCK`及短缺明细。超时或错误不能当成库存充足。

- `IngredientPort.get_ingredients()` 返回 `Ingredient`，包含 `ingredient_id`、`name`、每份整数分单价 `unit_price`、`amount_per_serving`、`unit`、`enabled` 和 `ingredient_version`。
- `IngredientPort.validate_recipe()` 接收 `RecipeItem` 清单，返回 `RecipeValidation`。通过时 `items` 提供标准化后的 `ingredient_id`、`quantity`、每份用量、单位和规格版本。预设配方另保存 `drink_id` 和 `recipe_version`。自定义配方的 `recipe_version` 为 `None`，对应 JSON 的 `null`。
- `InventoryPort.reserve()` 接收 `order_id` 和 `ReservationItem` 清单。每项包含 `ingredient_id`、正整数 `servings`、`amount_per_serving`、`unit` 和 `ingredient_version`。销售端将食材端的 `quantity` 映射为 `servings`。同一食材的份数合并后提交。
- 库存端按快照计算并保存 `base_amount = servings × amount_per_serving`。库存端负责用保存的基础用量校验、预留和记账。若出现小数规格，Python 端使用 `Decimal`，在跨进程适配器中保持小数精度。
- `InventoryPort.reserve()` 和 `settle()` 成功时返回 `InventoryResult("OK")`。`release_reservation()` 对接已约定的 `releaseReservation(order_id)`。`RELEASED`、`ALREADY_RELEASED` 或 `NO_ACTIVE_RESERVATION` 需同时带 `stock_deducted=False`，销售端才确认释放完成。
- 数据端按 `order_id` 幂等处理。相同快照重发返回第一次结果，快照冲突返回 `ORDER_CONFLICT`。无效份数和换算结果使用 `INVALID_SNAPSHOT`，单位不一致使用 `UNIT_MISMATCH`。扣库请求超时后用同一个订单号重试。

### 制饮

`MachinePort.dispense(request)` 对接 `POST /dispense`。销售端生成的请求格式如下。

```json
{
  "order_id": "f909d7690be44bd68691353062ecd57f",
  "machineId": "M01",
  "issuedAt": "2026-12-02T09:00:00.000Z",
  "maxDelaySeconds": 10,
  "items": [{"ingredient_id": "ING001", "servings": 2}]
}
```

`machineId` 取自机器配置。示例按 `servings` 发给机器端，如果联调统一使用 `quantity`，初始化 `SalesService` 时设置 `machine_quantity_field="quantity"`。`issuedAt` 在代码中使用 UTC 时间字符串，联调时需确认机器端采用同样的时间格式。

`MachinePort.get_dispense_result(order_id)` 对接 `GET /dispense/{order_id}`。适配器把机器结果转换为 `DispenseResult`。

| 机器端结果 | 适配器返回的 `status` | 销售端处理 |
| --- | --- | --- |
| `SUCCESS` | `SUCCESS` | 请求库存台账扣库 |
| `FAILED_NO_CONSUMPTION` | `FAILED_NO_CONSUMPTION` | 释放预留后全额退款 |
| `PARTIAL_CONSUMPTION` | `PARTIAL_CONSUMPTION` | 保留 `consumed`，等待团队确定部分消耗的结算和退款规则 |
| `200 + PROCESSING` | `PROCESSING` | 保留待确认状态，继续查询 |
| `404` | `NOT_FOUND` | 到 `issuedAt + maxDelaySeconds + 2 秒` 后，最后一次查询仍为 `404` 时才走释放和退款。这条分支适用于从未查到制作中的订单 |
| `410 + DISPENSE_EXPIRED` | `DISPENSE_EXPIRED` | 释放预留后全额退款 |

网络结果不明确时，适配器抛出 `TimeoutError`。销售端之后只查原制作请求。需要由 GUI 或外层定时任务每秒调用 `get_order_status()` 推进查询。`404` 退款规则依赖两端约定的时钟和可见性缓冲，联调时验证机器端受理后、实际出杯前即可查询到订单。`MachinePort.is_sellable()` 由调用方接入机器及货道可售检查。

### 支付与接入范围

未传入 `PaymentPort` 时使用 `DemoPayment` 模拟收款与全额退款，金额从订单快照读取。适配实际支付时，收款和退款结果不明确应返回 `PENDING` 或抛出 `TimeoutError`，销售端用原 `order_id` 查询后续结果。

代码提供单进程内存版 `SalesService`。团队接入时应在同一进程内复用实例，订单状态和模拟支付记录的生命周期与实例相同。GUI 路由、HTTP 客户端、正式支付、数据库与其他模块的实现由各端接入。连续重启后的订单恢复需要团队提供持久化订单和制作时限。部分出杯目前可透传实际消耗，团队确认规则后再接入部分库存结算。

## 本地运行示例

在项目根目录启动 Python，将下面的代码保存为临时脚本并运行。示例以测试替身实现食材、库存和机器接口。

```python
from sales.sales import (
    DispenseResult, Ingredient, InventoryResult, RecipeItem,
    RecipeValidation, SalesService, ValidatedItem,
)


class Ingredients:
    def get_ingredients(self):
        return (Ingredient("ING001", "糖浆", 300, 10, "ml", True, 1),)

    def validate_recipe(self, items):
        return RecipeValidation(True, tuple(
            ValidatedItem(item.ingredient_id, item.quantity, 10, "ml", 1)
            for item in items
        ))


class Inventory:
    def check_stock(self, items):
        return InventoryResult("OK", stock_deducted=False)

    def reserve(self, order_id, items):
        return InventoryResult("OK")

    def settle(self, order_id):
        return InventoryResult("OK", stock_deducted=True)

    def release_reservation(self, order_id):
        return InventoryResult("RELEASED", stock_deducted=False)


class Machine:
    def is_sellable(self, machine_id):
        return True

    def dispense(self, request):
        return DispenseResult("SUCCESS")

    def get_dispense_result(self, order_id):
        return DispenseResult("SUCCESS")


service = SalesService(Ingredients(), Inventory(), Machine())
order = service.create_order("M01", [RecipeItem("ING001", 2)])
assert order.payable_amount == 600
assert service.pay(order.order_id).order_status == "completed"
```
