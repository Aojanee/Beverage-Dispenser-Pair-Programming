# 需求与实现对应表

本表用于团队评审和活动 5 的人工代码审查。需求来源包括活动 1 设计、销售端结对记录和食材端结对记录。

| 需求 | 实现位置 | 验证用例 |
|---|---|---|
| `ingredient_id + 整数份数` 作为订单选择口径 | `SnapshotItem`、`DataMaintenanceService._normalize_items` | `test_duplicate_ingredient_is_aggregated_before_reservation` |
| 数据端按 `amount_per_serving` 转为基础用量 | `_normalize_items`、`reservation_items.base_amount` | `test_reserve_is_atomic_and_idempotent` |
| 同一食材多条明细合并 | `_normalize_items` | `test_duplicate_ingredient_is_aggregated_before_reservation` |
| 锁定每份用量、单位、食材版本和配方版本 | `reservation_items`、`snapshots_hash` | `test_snapshot_validation_and_old_version_acceptance` |
| 同一 `order_id` 相同请求幂等 | `reserve_stock` | `test_reserve_is_atomic_and_idempotent` |
| 同一 `order_id` 不同快照冲突 | `reserve_stock` 返回 `ORDER_CONFLICT` | `test_reserve_is_atomic_and_idempotent` |
| 库存不足整单失败，不允许部分预留 | `reserve_stock`、SQLite 事务 | `test_insufficient_stock_rolls_back_every_item` |
| 两笔订单并发抢最后一份库存 | `BEGIN IMMEDIATE` + `reserved_qty` 检查 | `test_concurrent_requests_cannot_oversell_last_serving` |
| 取消时释放预留但不改物理库存 | `release_reservation` | `test_release_reservation_is_idempotent_and_keeps_physical_stock` |
| 重复释放返回幂等成功 | `release_reservation` | `test_release_reservation_is_idempotent_and_keeps_physical_stock` |
| 无预留、无扣库时返回 `NO_ACTIVE_RESERVATION` | `release_reservation` | `test_release_reservation_is_idempotent_and_keeps_physical_stock` |
| 已实际扣库后禁止按预留释放 | `release_reservation` | `test_partial_consumption_deducts_actual_and_releases_remainder` |
| 出杯后按实际消耗结算 | `settle_consumption` | `test_partial_consumption_deducts_actual_and_releases_remainder` |
| 未消耗的剩余预留自动释放 | `settle_consumption` | `test_partial_consumption_deducts_actual_and_releases_remainder` |
| 防止重复结算、重复扣库 | `settle_consumption` | `test_partial_consumption_deducts_actual_and_releases_remainder` |
| 实际消耗不能超过预留 | `_normalize_actual_consumption` | `test_consumption_cannot_exceed_reservation` |
| 无实际消耗时应调用释放接口 | `settle_consumption` 返回 `INVALID_CONSUMPTION` | `test_zero_consumption_requires_release` |
| 补货并写库存流水 | `restock` | `test_restock_and_adjustment_are_idempotent` |
| 补货请求幂等 | `inventory_ledger.request_id` 唯一索引 | `test_restock_and_adjustment_are_idempotent` |
| 库存调整不能低于已预留量 | `adjust_stock` | `test_adjustment_cannot_drop_below_reserved` |
| 低库存按可用量判断 | `list_inventory` | `test_low_stock_query_uses_available_quantity` |
| 停用食材不能创建新预留 | `_normalize_items`、`reserve_stock` | `test_disabled_ingredient_is_rejected` |
| 用户购买次数、偏好饮品、最近购买时间 | `record_completed_sale`、`get_user_summary` | `test_user_summary_is_derived_from_sale_facts` |
| 提供跨语言 HTTP 联调入口 | `data_maintenance/http_server.py` | `test_health_inventory_and_reservation_over_http` |

## 尚未实现

- 已扣库订单退款后的物理库存回补 `REVERSAL`。
- 登录认证与接口权限。
- 正式生产数据库、分布式锁和消息队列。
- GUI 和用户分析图表页面。

这些内容不阻塞当前数据维护模块的演示和联调，可在活动 5 或后续迭代中完成。

