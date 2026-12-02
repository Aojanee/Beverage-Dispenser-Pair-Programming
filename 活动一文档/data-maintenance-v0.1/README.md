# 自动饮料机数据维护模块 v0.1

这是“数据维护”分工的初版可运行实现，供后续结对评审、接口联调和继续修改。项目只使用 Python 标准库和 SQLite，不需要安装第三方包。

## 已实现的功能

- 食材库存查询、可用量与低库存查询。
- 按 `ingredient_id + 整数 servings + 订单快照` 校验并原子预留库存。
- 订单快照校验：`amount_per_serving`、`unit`、`ingredient_version`、`recipe_version`。
- 同一食材多条明细自动合并。
- `order_id` 幂等：相同快照重复预留不重复占库，不同快照返回 `ORDER_CONFLICT`。
- 取消或退款前释放预留，支持 `RELEASED`、`ALREADY_RELEASED`、`NO_ACTIVE_RESERVATION`。
- 制作结束后按实际消耗扣库，并自动释放剩余预留。
- 已结算订单防止重复扣库。
- 补货、库存调整和库存流水。
- 用户购买事实记录及购买次数、偏好饮品、最近购买时间统计。
- SQLite 事务和并发写锁，避免两笔订单同时抢到同一份库存。

## 工程结构

```text
data-maintenance-v0.1/
├─ data_maintenance/
│  ├─ catalog.py         食材端目录适配器
│  ├─ db.py              SQLite 连接与事务
│  ├─ demo.py            命令行演示
│  ├─ errors.py          统一业务结果码
│  ├─ http_server.py     无第三方依赖的 HTTP 接口
│  ├─ models.py          请求和响应数据模型
│  ├─ schema.sql         数据库结构
│  └─ service.py         核心业务服务
├─ samples/
│  ├─ demo_catalog.json
│  ├─ demo_inventory.json
│  └─ reserve_request.json
├─ tests/
│  └─ test_service.py
├─ API_CONTRACT.md
├─ REQUIREMENTS_TRACE.md
├─ pyproject.toml
└─ README.md
```

## 环境要求

- Python 3.10 或更高版本。
- 不需要安装第三方库。

在项目根目录运行。

## 运行自动化测试

```powershell
python -m unittest discover -s tests -v
```

测试使用临时 SQLite 数据库，覆盖库存不足、原子预留、幂等、订单冲突、取消释放、部分消耗结算、补货、库存调整和用户统计。

## 运行命令行演示

```powershell
python -m data_maintenance.demo --db demo-data.sqlite3
```

演示会依次执行：

1. 库存检查。
2. 创建预留。
3. 重复预留并验证幂等。
4. 按实际消耗结算并释放剩余预留。
5. 记录销售事实。
6. 查询用户统计。
7. 尝试结算后释放，并返回 `STOCK_ALREADY_DEDUCTED`。

## 启动 HTTP 接口

```powershell
python -m data_maintenance.http_server --db data-maintenance.sqlite3 --seed-demo
```

默认监听 `http://127.0.0.1:8080`。服务启动后可以先检查：

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
Invoke-RestMethod http://127.0.0.1:8080/inventory
```

完整接口和示例见 `API_CONTRACT.md`。

## 和其他模块的边界

- 食材端负责食材主数据、单位、每份用量、版本和配方。
- 销售端负责订单创建、付款、退款和订单状态。
- 数据维护模块负责库存校验、预留、实际消耗结算、释放、补货、流水和用户统计。
- GUI 只调用接口，不直接修改库存。
- 机器维护发起补货和库存调整，数据维护负责执行并写流水。

本实现接收销售端已经通过食材端校验的标准化快照，但会在首次预留时重新检查字段、正整数、单位、版本和换算结果。

## 当前版本边界

- 这是课程 Demo 的初版，不包含登录认证、HTTP 权限控制和分布式事务。
- SQLite 适合单机 Demo；正式多实例部署应改用支持行锁的数据库。
- 用户统计依赖销售端在订单完成后调用“记录销售事实”接口。
- 制作只消耗部分食材时，制作控制模块需要上报每种食材的实际消耗基础量；若未提供，则按完整预留量扣减。
- 退货后的物理库存回补接口暂未实现；当前只支持制作前退款时释放预留。
- `VERSION`、请求签名、HTTPS 和日志脱敏不属于本版本范围。

## 人工审查重点

所有由 AI 生成的代码在合入团队工程前，应重点审查：

- 是否允许任何模块绕过 Service 直接修改库存。
- 同一 `order_id` 是否会重复预留或重复扣库。
- 库存不足时是否完整回滚。
- 订单快照是否在预留后保持不变。
- 实际消耗是否不超过预留量，剩余预留是否正确释放。
- 库存流水是否满足 `before_qty + delta_qty = after_qty`。
- 用户统计是否完全由销售事实派生。

