# 自动饮料机 GUI 模块（第一部分）

## 1. 运行环境

- Python 3.9 或更新版本
- Tkinter（Python 标准库；Windows 官方 Python 安装包通常自带）
- 不需要安装第三方 Python 包

## 2. 运行

在本目录执行：

```bash
python main.py
```

模拟制作失败并展示退款状态：

```bash
python main.py --demo-failure
```

默认启动 `DemoBackend`，可以独立演示食材选择、数量增减、订单创建、模拟支付、取消订单、订单状态展示和失败退款提示。

## 3. 当前代码与团队后端的对应关系

GUI 通过 `Backend` 接口调用后端，不在界面层直接修改库存或实现支付。

- `SalesServiceBackend` 已按仓库 `sales/sales.py` 的实际接口适配：`create_order(machine_id, RecipeItem...)`、`pay(order_id)`、`cancel_order(order_id)`、`get_order_status(order_id)`。
- 销售端金额单位为人民币分，GUI 统一格式化为元。
- 食材目录字段映射 `ingredient_id`、`name`、`unit_price`、`unit`、`enabled`。
- 当前销售端 `create_order` 只接收 `machine_id` 和食材编号/整数份数，没有 `drink_id`、杯型、甜度、冰量或独立报价接口。因此本版 GUI 只提交后端已经支持的食材清单，不伪造这些参数；预估金额仅用于界面参考，订单创建后以销售端返回的 `payable_amount` 为准。
- 当前机器维护代码提供 `MachineService.is_sellable(machine_id)`；数据端库存代码提供库存查询，但库存不由 GUI 修改。

## 4. 接入真实模块

团队集成入口创建好真实 `SalesService` 后，可注入适配器：

```python
from tkinter import Tk
from backend import SalesServiceBackend
from main import BeverageGUI

# sales_service 必须由团队用真实 IngredientPort、InventoryPort、MachinePort 创建。
backend = SalesServiceBackend(
    sales_service,
    ingredient_provider=ingredient_service,
    machine_status_provider=machine_service,
)
root = Tk()
BeverageGUI(root, backend)
root.mainloop()
```

其中 `ingredient_service` 是创建 `SalesService` 时使用的同一个食材端服务对象，`machine_service` 是创建 `SalesService` 时使用的同一个机器维护服务对象。真实接入时还需按团队最终集成入口调整导入路径。如需在界面显示数据端的实时可用库存，可在 `SalesServiceBackend` 外层扩展 `list_ingredients()`，将库存服务返回的 `available_qty` 合并到 `IngredientView.available_quantity`。库存校验和预留仍由销售端/数据端完成，不能只依赖 GUI 的显示值。

## 5. 状态和异常处理

- 待支付订单允许支付或取消。
- 支付中、制作中、制作结果待确认、退款中只允许查询状态。
- 制作完成、已取消、已退款等终态允许开始新订单。
- 网络或查询异常时保留已获得的原订单号，并提示先查询原订单，不自动创建第二笔订单。
- 当前仓库销售端 `create_order()` 尚未接收 `request_id/idempotency_key`。若将来通过网络调用时出现“创建订单请求已到达后端、但响应丢失”，需要销售端补充幂等键后才能可靠找回该订单；GUI 单独无法保证这一场景不重复创建。
- `current_order.json` 仅保存 GUI 最近一次订单号、机器号和购物配置，不代表后端订单持久化。仓库销售端当前为内存状态，进程重启后仍需后端数据库/持久化方案才能真正恢复订单。

## 6. 文件结构

```text
GUI/
├── main.py       # Tkinter 图形界面
├── backend.py    # Demo 后端与销售端适配器
└── README.md     # 运行与接口说明
```

## 7. 重要边界

本提交是 GUI 第一版，可独立运行并演示交互；真实跨模块运行需要团队在统一入口中构造 `SalesService`，并将食材端、数据端和机器维护端的实现注入其接口。当前仓库销售端是 Python 类接口而非独立 HTTP 服务，不能仅凭 GUI 地址直接调用；需要团队集成入口或后续增加销售端 HTTP 适配层。
