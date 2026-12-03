# 给成员1 GUI同学的后端交接

成员6交付后端公共数据结构、模块集成和可调用接口；GUI布局、控件、提示与图形启动装配由成员1完成。当前后端采用单进程Python方法调用，支付和设备均为模拟，没有统一的订单HTTP服务。

## 交付内容

| 内容 | 位置 | 用途 |
|---|---|---|
| 应用构造与后端端口 | `beverage_backend/` | 创建共享服务；提供GUI需要的目录、订单、推荐及维护能力 |
| 后端实现依赖 | `ingredient_service/`、`data_maintenance/`、`machine/`、`sales/` | 食材配方、SQLite库存、模拟设备、销售支付退款；需要一起交付 |
| 原GUI边界类型与适配器 | `GUI/backend.py` | 当前IntegratedGUIBackend直接依赖此原始文件，不能漏交 |
| 原GUI成果 | `GUI/`五个原始文本文件 | 保留成员1交付版本，未新增窗口、控件或提示实现 |
| 接口说明 | [GUI接口说明.md](GUI接口说明.md) | 输入输出、单位、状态、异常、生命周期及限制 |
| 可运行示例 | [gui_backend_demo.py](../examples/gui_backend_demo.py) | 无界面调用后端，生成真实返回结构 |
| 示例数据 | [gui_backend_samples.json](../examples/gui_backend_samples.json) | 初始目录及6款饮品、正常交易、取消、失败、部分出料退款、缺料推荐 |
| 初始化数据及结构 | `ingredient_service/data/*.json`、`data_maintenance/schema.sql` | 食材与配方配置、基础数据库结构；应用负责补货进度表和演示库存初始化 |
| 验证代码 | `tests/`、`ingredient_service/tests/`、原`GUI/tests/` | 后端及原DemoBackend测试；统一入口应发现140项 |
| 逐文件交付白名单 | [交付文件清单.txt](交付文件清单.txt) | 整理交付分支或独立导出目录时，只取这些文件 |

初始化库存由`create_demo_application()`按食材每份量生成：默认各10份、容量20份，机器M01；无需拷贝某次验收的SQLite文件。`data_maintenance/samples/`为原数据端单模块示例；本次GUI联调优先使用`examples/gui_backend_samples.json`。

## 最短运行路径

Python3.10或更新，只需要标准库，后端不需要Tkinter。从仓库根目录的终端执行：

```bash
python3 -m examples.gui_backend_demo
python3 -m beverage_backend.verify
```

需要重新生成JSON文件时：

```bash
python3 -m examples.gui_backend_demo --output examples/gui_backend_samples.json
```

示例输出是Python数据对象转为JSON的快照，不代表存在同名HTTP地址；订单号和会话号每次生成不同。示例不修改源配置，所有运行数据在临时目录，结束即清理。

## 接入约定

先读接口说明，再由GUI创建并持有同一组`app`和`backend`。所有按钮调用共享backend，退出时关闭app。不能用示例JSON中的订单号调用新启动的后端，也不能让GUI直接改SQLite、扣库存或发起独立支付。

六款预设可以通过食材服务查询和后端端口推荐；当前创建订单提交的是食材编号及正整数份数，尚无直接接收drink_id的创建方法。图形展示和交互由GUI同学自行接入。
