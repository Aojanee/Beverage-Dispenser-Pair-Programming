# 数据维护模块接口契约 v0.1

本文档定义数据维护模块与销售端、食材端、GUI 和机器维护之间的初版接口。所有库存金额都不是货币金额；“金额”只指食材的实际库存用量。

## 1. 统一响应结构

所有业务响应使用同一层结构：

```json
{
  "success": true,
  "code": "RESERVED",
  "message": "库存预留成功",
  "order_id": "O20261201001",
  "released": false,
  "stock_deducted": false,
  "reservation_status": "RESERVED",
  "data": {}
}
```

调用方必须依据 `code` 判断业务结果，不能解析 `message`。

## 2. 订单快照

销售端创建订单时保存食材端返回的规格快照，预留时传给数据端：

```json
{
  "order_id": "O20261201001",
  "user_id": "USER-001",
  "items": [
    {
      "ingredient_id": "COFFEE_LIQUID",
      "servings": 2,
      "amount_per_serving": 30,
      "unit": "ml",
      "ingredient_version": 1,
      "recipe_version": 1
    },
    {
      "ingredient_id": "PEARL",
      "servings": 1,
      "amount_per_serving": 20,
      "unit": "g",
      "ingredient_version": 1,
      "recipe_version": 1
    }
  ]
}
```

约束：

- `servings` 和 `amount_per_serving` 必须是正整数。
- 数据端按 `base_amount = servings × amount_per_serving` 重新计算，不信任调用方提供的计算结果。
- 同一食材出现多次且快照参数一致时自动合并。
- 同一食材出现多次但单位、每份用量、版本或配方版本不同时，返回 `INVALID_SNAPSHOT`。
- `ingredient_version` 可以早于食材端当前版本；这表示订单锁定的是旧规格。版本不能晚于当前版本。
- 单位必须与食材主数据一致，否则返回 `UNIT_MISMATCH`。
- 已停用食材不能创建新预留，但已经创建的预留仍可继续结算。

## 3. 库存接口

### 3.1 查询库存

```http
GET /inventory?ingredient_ids=COFFEE_LIQUID,PEARL
```

返回 `stock_qty`、`reserved_qty`、`available_qty`、`unit`、`safety_stock` 和更新时间。

### 3.2 查询单个食材可用库存

```http
GET /inventory/COFFEE_LIQUID
```

### 3.3 查询低库存

```http
GET /inventory/low-stock
```

低库存条件为 `available_qty <= safety_stock`。

### 3.4 批量检查库存

```http
POST /inventory/check
```

请求体与订单快照的 `items` 相同。该接口只检查，不改变库存。

库存不足：

```json
{
  "success": false,
  "code": "INSUFFICIENT_STOCK",
  "data": {
    "shortages": [
      {
        "ingredient_id": "COFFEE_LIQUID",
        "unit": "ml",
        "required_amount": 60,
        "available_amount": 25,
        "missing_amount": 35
      }
    ]
  }
}
```

## 4. 预留接口

```http
POST /reservations
```

请求体见第 2 节。

主要结果：

| 结果码 | 成功 | 含义 |
|---|---:|---|
| `RESERVED` | 是 | 首次预留成功 |
| `ALREADY_RESERVED` | 是 | 相同订单和相同快照的幂等返回 |
| `INSUFFICIENT_STOCK` | 否 | 库存不足，所有食材均不会部分预留 |
| `ORDER_CONFLICT` | 否 | 同一 `order_id` 使用了不同快照，或订单状态不允许再次预留 |
| `INVALID_SNAPSHOT` | 否 | 份数、每份用量、版本或字段结构非法 |
| `UNIT_MISMATCH` | 否 | 快照单位与食材主数据或库存单位不一致 |
| `INGREDIENT_NOT_FOUND` | 否 | 食材主数据或库存记录不存在 |
| `INGREDIENT_DISABLED` | 否 | 食材已经停用 |
| `CONFLICT_RETRY` | 否 | 数据库暂时锁冲突，使用相同请求重试 |

预留只会增加 `reserved_qty`，不会改变 `stock_qty`，也不会生成销售库存流水。

## 5. 释放预留接口

```http
POST /reservations/O20261201001/release
```

主要结果：

| 结果码 | 成功 | `released` | `stock_deducted` | 含义 |
|---|---:|---:|---:|---|
| `RELEASED` | 是 | `true` | `false` | 本次成功释放有效预留 |
| `ALREADY_RELEASED` | 是 | `false` | `false` | 此前已释放，幂等成功 |
| `NO_ACTIVE_RESERVATION` | 是 | `false` | `false` | 没有预留记录，也没有实际扣库 |
| `STOCK_ALREADY_DEDUCTED` | 否 | `false` | `true` | 订单已结算，不能按预留释放 |

释放时只减少 `reserved_qty` 并写预留事件，不修改 `stock_qty`。

## 6. 实际消耗结算接口

```http
POST /reservations/O20261201001/settle
```

按预留量全额消耗时，请求体可以为空：

```json
{}
```

只消耗部分食材时：

```json
{
  "actual_items": [
    {
      "ingredient_id": "COFFEE_LIQUID",
      "consumed_amount": 55,
      "unit": "ml"
    },
    {
      "ingredient_id": "PEARL",
      "consumed_amount": 20,
      "unit": "g"
    }
  ]
}
```

处理规则：

1. 未出现在 `actual_items` 中的食材按 `0` 消耗处理。
2. 实际消耗不能超过该食材的预留量。
3. 订单全部预留量都会退出 `reserved_qty`。
4. `stock_qty` 只扣除实际消耗量。
5. 未消耗的剩余预留自动释放。
6. `SALE` 流水只记录实际消耗的非零数量。
7. 实际消耗总量为零时返回 `INVALID_CONSUMPTION`，应改调释放接口。

## 7. 补货和库存调整

### 7.1 补货

```http
POST /restocks
```

```json
{
  "request_id": "RESTOCK-20261201-001",
  "ingredient_id": "COFFEE_LIQUID",
  "qty": 100,
  "operator": "maintainer-01"
}
```

`request_id` 用于幂等。相同 `request_id` 重复提交返回 `ALREADY_APPLIED`，不会重复增加库存。

### 7.2 库存调整

```http
POST /stock-adjustments
```

```json
{
  "request_id": "ADJUST-20261201-001",
  "ingredient_id": "COFFEE_LIQUID",
  "delta_qty": -10,
  "operator": "admin",
  "reason": "盘点误差"
}
```

调整后库存不能低于已预留数量。

## 8. 库存流水

```http
GET /ledger?ingredient_id=COFFEE_LIQUID&limit=100
GET /ledger?order_id=O20261201001
```

每次实际库存变化满足：

```text
after_qty = before_qty + delta_qty
```

流水只追加，不提供覆盖或删除接口。

## 9. 用户分析

销售端在订单完成后记录销售事实：

```http
POST /sales
```

```json
{
  "order_id": "O20261201001",
  "user_id": "USER-001",
  "drink_id": "CUSTOM_COFFEE_PEARL",
  "amount_cents": 1200,
  "sold_at": "2026-12-01T12:00:00+08:00"
}
```

查询统计：

```http
GET /users/USER-001/summary?start=2026-12-01T00:00:00%2B08:00&end=2026-12-31T23:59:59%2B08:00
```

返回购买次数、偏好饮品、最近购买时间和总消费金额。统计由 `sale_facts` 聚合得到，不单独保存无法核对的购买计数。

## 10. 状态约束

预留状态转换：

```text
RESERVED --release--> RELEASED
RESERVED --settle---> SETTLED
RELEASED --release--> RELEASED（ALREADY_RELEASED）
SETTLED  --settle---> SETTLED（ALREADY_SETTLED）
```

禁止：

- `RELEASED -> RESERVED`
- `SETTLED -> RESERVED`
- 结算后再次释放并回补物理库存
- 同一 `order_id` 用不同快照覆盖原预留

