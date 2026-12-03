# 自动饮料机后端与GUI接口交接

本项目组合食材配方、SQLite库存、模拟设备和销售服务。成员6提供后端公共数据结构、集成及接口说明；GUI布局、控件和交互由成员1实现。保留原GUI成果，未新增图形界面实现。

从[GUI交接入口](交付文档/README.md)开始阅读，接口输入输出、状态和错误见[GUI接口说明](交付文档/GUI接口说明.md)。

Python3.10或更新，仅标准库。当前后端通过同进程Python方法调用，支付和设备为模拟，没有统一订单HTTP服务。从仓库根目录执行：

```bash
python3 -m examples.gui_backend_demo
python3 -m beverage_backend.verify
```

示例展示初始目录、六款预设，以及正常购买、取消、失败退款、部分出料按实扣料后全额模拟退款、库存不足与可做饮品推荐。静态响应快照见[示例数据](examples/gui_backend_samples.json)，不需要启动GUI或复制某次运行的数据库。

| 目录 | 用途 |
|---|---|
| `beverage_backend/` | 共享应用构造、模块适配、机器与库存协调、后端演示及统一验证 |
| `ingredient_service/` | 食材、六款预设配方、校验与推荐；配置在data/ |
| `data_maintenance/` | SQLite库存、预留、结算、流水、统计和基础SQL结构 |
| `machine/` | 模拟设备、货道、补货和故障 |
| `sales/` | 订单快照、模拟支付退款和交易状态编排 |
| `GUI/` | 成员1原始界面及边界类型；后端端口依赖GUI/backend.py |
| `交付文档/`、`examples/` | GUI交接说明、逐文件交付清单、可运行示例和JSON快照 |
| `tests/`、`ingredient_service/tests/`、`GUI/tests/` | 后端及原DemoBackend验证；统一入口共140项 |

创建订单前只读预检查库存，不足不建单；付款仍原子预留，以处理建单后的库存变化。界面不能自行扣库、收款或回补已消耗原料。运行期间共享同一app，退出关闭；演示数据在临时目录，订单、支付和设备为内存状态，不支持整进程重启后的完整恢复。
