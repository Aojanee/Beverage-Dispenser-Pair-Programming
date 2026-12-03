# 自动饮料机 GUI 模块（第一部分）

## 1. 运行环境

- Python 3.10 或更新版本
- Tkinter（Python 标准库；Windows 官方 Python 安装包通常自带）
- 不需要安装第三方 Python 包

## 2. 运行方式

**默认模式：连接团队整合后的后端。**

在仓库根目录执行：

```bash
python -m GUI.main
```

也可以进入 `GUI` 目录后执行：

```bash
python main.py
```

默认启动时，GUI 使用 `create_demo_application()` 创建共享应用，再通过 `IntegratedGUIBackend` 连接食材、库存、机器和销售模块。应用实例会一直保留到窗口关闭，退出时清理临时演示数据。

**独立模拟模式：**

```bash
python -m GUI.main --demo
```

模拟制作失败并展示退款状态：

```bash
python -m GUI.main --demo-failure
```

`--demo` 和 `--demo-failure` 使用 GUI 原有的 `DemoBackend`，不连接团队整合模块。保留该模式用于界面单独演示和故障分支展示。

## 3. GUI 与后端接口

GUI 通过 `Backend` 接口调用后端，不在界面层直接修改库存、收款或执行制饮。

- 默认使用 `beverage_backend.gui_backend.IntegratedGUIBackend`。
- 集成入口由 `beverage_backend.application.create_demo_application()` 创建。
- 食材目录返回 `ingredient_id`、`name`、`unit_price`、`unit`、`available_quantity` 和 `enabled`。
- GUI 下单统一提交机器编号、食材编号和正整数份数；当前销售端没有 `drink_id`、杯型、甜度、冰量或独立报价接口，因此本版不伪造这些参数。
- 金额使用人民币分。界面预估金额仅供参考，订单创建后以销售端返回的 `payable_amount` 为准。
- 库存检查、预留、结算和退款由后端负责；GUI 只展示后端返回的订单、支付、制作和库存状态。

## 4. 当前演示边界

默认整合后端使用同一进程内的食材、SQLite 库存、模拟机器和销售服务：

- 食材、库存、机器和销售模块通过统一应用实例连接。
- 支付和设备制饮仍为模拟实现，不是真实支付渠道或实体设备。
- 演示应用使用临时目录初始化库存和食材数据，窗口关闭后清理。
- 订单、支付和设备状态目前保存在内存中；程序重启后不能完整恢复原订单。
- `current_order.json` 只保存 GUI 最近一次订单号、机器号和购物配置，不是后端订单数据库。若启动后提示旧订单无法查询，应先核实旧订单，再按界面提示清除本地记录。

## 5. 状态和异常处理

- 待支付订单允许支付或取消。
- 支付中、制作中、制作结果待确认、退款中只允许查询状态。
- 制作完成、已取消、已退款等终态允许开始新订单。
- 网络或查询异常时保留已获得的原订单号，并提示先查询原订单，不自动创建第二笔订单。
- 库存显示仅用于选择提示；提交订单和支付时仍以销售端、库存端的实时校验结果为准。

## 6. 验证

在仓库根目录执行 GUI 测试：

```bash
python -m unittest discover -s GUI/tests -v
```

执行仓库统一测试：

```bash
python -m beverage_backend.verify
```

新增的集成测试不启动 Tk 窗口，直接验证 GUI 适配器能否读取整合食材目录、创建订单、取消订单并完成模拟制饮。

## 7. 文件结构

```text
GUI/
├── main.py                         # Tkinter 图形界面及整合后端启动入口
├── backend.py                      # GUI 数据结构、后端协议和独立模拟后端
├── README.md                       # 运行与接口说明
└── tests/
    ├── test_backend.py             # 独立模拟后端测试
    └── test_integrated_backend.py  # 团队整合后端接口测试
```
