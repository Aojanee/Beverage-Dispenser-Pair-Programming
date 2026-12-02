# 机器维护端交接

自动饮料机的第 (5) 个组件：货道台账、补货、故障工单，以及 Demo 阶段的制饮服务。
仅依赖 Python 标准库，Python 3.9 及以上可运行。

## 目录

```
machine/
  models.py     实体、枚举与状态常量（ConsumedItem 字段与销售端一致）
  service.py    MachineService：台账、补货、故障、制饮、审计
  http_api.py   标准库 HTTP 适配器（可选，独立进程联调用）
  demo.py       主路径演示
tests/
  test_machine.py   15 个单元测试
```

## 运行

在仓库根目录（与 `sales/` 同级）执行：

```bash
python -m machine.demo            # 跑一遍主路径
python -m machine.demo --serve    # 跑完演示后启动 HTTP 服务，默认 127.0.0.1:8005
python -m unittest discover -s tests -v
```

## 和销售端对接

`MachineService` 直接实现了 `sales.sales.MachinePort` 的三个方法，同进程可直接传入：

```python
from machine.service import MachineService
from sales.sales import SalesService

machine = MachineService()
machine.register_machine("M01", "1F 大厅", [
    {"slot_id": "A1", "sku_id": "ING_COLA", "capacity": 10, "qty_ref": 5},
])

sales = SalesService(ingredients, inventory, machine)   # machine 即 MachinePort
```

### 请求字段

与 `sales/README.md` 一致，兼容 `quantity` 别名：

```json
{
  "order_id": "f909d7690be44bd68691353062ecd57f",
  "machineId": "M01",
  "issuedAt": "2026-12-02T09:00:00.000Z",
  "maxDelaySeconds": 10,
  "items": [{"ingredient_id": "ING_COLA", "servings": 1}]
}
```

`ingredient_id` 与货道台账的 `sku_id` 同码（团队约定），按 `machineId + sku_id` 找货道；
同 SKU 多个货道时取余量最多的那个。

### 返回状态

| status | 含义 | 销售端处理 |
| --- | --- | --- |
| `SUCCESS` | 全部出料完成 | 请求库存扣减 |
| `FAILED_NO_CONSUMPTION` | 未出料，食材未消耗 | 释放预留后全额退款 |
| `PARTIAL_CONSUMPTION` | 部分出料，`consumed` 为实际用量 | 结算规则待团队确认 |
| `DISPENSE_EXPIRED` | 请求迟到，已拒绝、未出料 | 释放预留后全额退款 |
| `NOT_FOUND` | 仅查询接口返回：从未受理 | 到 `issuedAt + maxDelaySeconds + 2s` 后仍为 404 才退款 |

`consumed` 的字段是 `slotId`、`skuId`、`servings`，与 `sales.sales.ConsumedItem` 完全一致，
销售端不需要转换。

### 幂等与超时

- `order_id` 是幂等键：重复请求返回首次结果，不会出第二杯。
- 收到请求时若已超过 `issuedAt + maxDelaySeconds`，直接拒绝并记 `DISPENSE_EXPIRED`，之后同一 `order_id` 不会再补做。
- 销售端超时后调用查询接口，不要重发。

## HTTP 接口（可选）

`python -m machine.demo --serve` 启动后：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| GET | `/machines` | 机器列表 |
| GET | `/machines/{id}/availability` | 货道状态与余量参考值，供下单前校验 |
| GET | `/dispense/{order_id}` | 查询制饮结果；未知返回 404，迟到返回 410 |
| POST | `/dispense` | 制饮请求；迟到返回 410 |
| POST | `/machines/{id}/restock` | 补货，body：`{"items":[{"slot_id","servings"}]}` |
| POST | `/machines/{id}/faults` | 上报故障，生成工单并停售 |
| POST | `/tickets/{ticket_id}/resolve` | 工单完成，恢复可售 |

## 职责边界

- 本模块只维护**货道余量参考值** `qty_ref`，不是库存账本；预留与扣减归数据端。
- 配方与食材定义归食材端；本模块只按 `ingredient_id` 找货道。
- 实际出杯是模拟的：默认成功，可用 `plan_dispense(order_id, mode)` 预设 `FAIL` / `PARTIAL` 演示失败分支。

## 联调验证

已用 `sales/sales.py` 的真实实现做过两条链路验证：

- 正常下单：`create_order → pay → dispense(SUCCESS) → settle`，订单 `completed`，货道余量 5 → 3。
- 设备故障：`plan_dispense(FAIL)` 后 `pay`，订单 `refunded`，预留已释放，货道余量不变。

## 限制

- 数据在内存中，进程重启后清空；订单恢复需要团队提供持久化。
- 出杯是同步执行，`PROCESSING` 只在接口上保留语义，Demo 不会真的返回。
- 未接真实传感器；`qty_ref` 由补货和出杯模拟更新。