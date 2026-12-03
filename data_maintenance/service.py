from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .catalog import IngredientCatalog
from .db import Database
from .errors import BusinessError, Code
from .models import (
    NormalizedItem,
    OperationResult,
    SnapshotItem,
    normalize_iso_utc,
    require_nonempty_text,
    require_plain_int,
    utc_now_iso,
)


class DataMaintenanceService:
    """自动饮料机数据维护模块初版。

    库存数量全部使用整数基础单位（ml、g、个等）。订单中的“份数”通过
    ``amount_per_serving`` 换算，换算后的 ``base_amount`` 才进入库存台账。
    """

    def __init__(
        self,
        db_path: str | Path,
        catalog: IngredientCatalog,
        *,
        initialize: bool = True,
    ):
        self.db = Database(db_path)
        self.catalog = catalog
        if initialize:
            self.db.initialize()

    # ------------------------------------------------------------------
    # Demo / initial data
    # ------------------------------------------------------------------
    def seed_inventory(
        self,
        items: Iterable[Mapping[str, Any]],
        *,
        overwrite: bool = False,
    ) -> OperationResult:
        now = utc_now_iso()
        inserted: list[dict[str, Any]] = []
        try:
            with self.db.transaction() as conn:
                if overwrite and conn.execute(
                    "SELECT 1 FROM reservations WHERE status = 'RESERVED' LIMIT 1"
                ).fetchone():
                    return OperationResult(
                        False, Code.ORDER_CONFLICT,
                        "存在有效预留，不能覆盖初始化库存；请使用补货或库存调整接口",
                    )
                for raw in items:
                    ingredient_id = require_nonempty_text(
                        "ingredient_id", raw.get("ingredient_id")
                    )
                    display_name = require_nonempty_text(
                        "display_name", raw.get("display_name")
                    )
                    unit = require_nonempty_text("unit", raw.get("unit"))
                    stock_qty = require_plain_int(
                        "stock_qty", raw.get("stock_qty"), minimum=0
                    )
                    reserved_qty = require_plain_int(
                        "reserved_qty", raw.get("reserved_qty", 0), minimum=0
                    )
                    safety_stock = require_plain_int(
                        "safety_stock", raw.get("safety_stock", 0), minimum=0
                    )
                    enabled = 1 if bool(raw.get("enabled", True)) else 0
                    if reserved_qty > stock_qty:
                        raise ValueError("reserved_qty must be <= stock_qty")

                    sql = (
                        """
                        INSERT INTO inventory
                            (ingredient_id, display_name, unit, stock_qty,
                             reserved_qty, safety_stock, enabled, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """
                        if not overwrite
                        else
                        """
                        INSERT INTO inventory
                            (ingredient_id, display_name, unit, stock_qty,
                             reserved_qty, safety_stock, enabled, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(ingredient_id) DO UPDATE SET
                            display_name = excluded.display_name,
                            unit = excluded.unit,
                            stock_qty = excluded.stock_qty,
                            reserved_qty = excluded.reserved_qty,
                            safety_stock = excluded.safety_stock,
                            enabled = excluded.enabled,
                            updated_at = excluded.updated_at
                        """
                    )
                    try:
                        conn.execute(
                            sql,
                            (
                                ingredient_id,
                                display_name,
                                unit,
                                stock_qty,
                                reserved_qty,
                                safety_stock,
                                enabled,
                                now,
                            ),
                        )
                    except sqlite3.IntegrityError:
                        if overwrite:
                            raise
                        # Preserve existing data when seeding is not overwrite mode.
                        continue
                    inserted.append(
                        {
                            "ingredient_id": ingredient_id,
                            "display_name": display_name,
                            "unit": unit,
                            "stock_qty": stock_qty,
                            "reserved_qty": reserved_qty,
                            "safety_stock": safety_stock,
                            "enabled": bool(enabled),
                        }
                    )
            return OperationResult(
                True,
                Code.OK,
                "库存初始数据已写入",
                data={"items": inserted},
            )
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_QUANTITY, str(exc))
        except sqlite3.Error as exc:
            return self._sqlite_error(exc)

    # ------------------------------------------------------------------
    # Inventory and snapshots
    # ------------------------------------------------------------------
    def list_inventory(
        self,
        ingredient_ids: Sequence[str] | None = None,
        *,
        low_stock_only: bool = False,
        include_disabled: bool = False,
    ) -> OperationResult:
        clauses: list[str] = []
        params: list[Any] = []
        if ingredient_ids:
            placeholders = ",".join("?" for _ in ingredient_ids)
            clauses.append(f"ingredient_id IN ({placeholders})")
            params.extend(ingredient_ids)
        if not include_disabled:
            clauses.append("enabled = 1")
        if low_stock_only:
            clauses.append("(stock_qty - reserved_qty) <= safety_stock")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.reader() as conn:
            rows = conn.execute(
                f"""
                SELECT ingredient_id, display_name, unit, stock_qty, reserved_qty,
                       stock_qty - reserved_qty AS available_qty, safety_stock,
                       enabled, updated_at
                FROM inventory
                {where}
                ORDER BY ingredient_id
                """,
                params,
            ).fetchall()
        return OperationResult(
            True,
            Code.OK,
            "库存查询成功",
            data={"items": [self._inventory_row(row) for row in rows]},
        )

    def get_available_stock(self, ingredient_id: str) -> OperationResult:
        try:
            ingredient_id = require_nonempty_text("ingredient_id", ingredient_id)
        except ValueError as exc:
            return OperationResult(False, Code.INGREDIENT_NOT_FOUND, str(exc))
        with self.db.reader() as conn:
            row = conn.execute(
                """
                SELECT ingredient_id, display_name, unit, stock_qty, reserved_qty,
                       stock_qty - reserved_qty AS available_qty, safety_stock,
                       enabled, updated_at
                FROM inventory
                WHERE ingredient_id = ?
                """,
                (ingredient_id,),
            ).fetchone()
        if row is None:
            return OperationResult(
                False,
                Code.INGREDIENT_NOT_FOUND,
                "食材库存记录不存在",
                data={"ingredient_id": ingredient_id},
            )
        return OperationResult(
            True,
            Code.OK,
            "可用库存查询成功",
            data={"item": self._inventory_row(row)},
        )

    def check_stock(self, items: Iterable[Mapping[str, Any]]) -> OperationResult:
        try:
            normalized = self._normalize_items(items)
        except BusinessError as exc:
            return OperationResult(False, exc.code, exc.message, data=exc.data)

        with self.db.reader() as conn:
            rows = self._load_inventory_rows(conn, normalized)
        shortages: list[dict[str, Any]] = []
        for item in normalized:
            row = rows.get(item.ingredient_id)
            if row is None:
                shortages.append(
                    {
                        "ingredient_id": item.ingredient_id,
                        "unit": item.unit,
                        "required_amount": item.base_amount,
                        "available_amount": 0,
                        "missing_amount": item.base_amount,
                    }
                )
                continue
            if row["unit"] != item.unit:
                return OperationResult(
                    False,
                    Code.UNIT_MISMATCH,
                    "库存单位与订单快照单位不一致",
                    data={
                        "ingredient_id": item.ingredient_id,
                        "snapshot_unit": item.unit,
                        "inventory_unit": row["unit"],
                    },
                )
            if not bool(row["enabled"]):
                return OperationResult(
                    False,
                    Code.INGREDIENT_DISABLED,
                    "食材库存已停用",
                    data={"ingredient_id": item.ingredient_id},
                )
            available = int(row["stock_qty"]) - int(row["reserved_qty"])
            if available < item.base_amount:
                shortages.append(
                    {
                        "ingredient_id": item.ingredient_id,
                        "unit": item.unit,
                        "required_amount": item.base_amount,
                        "available_amount": available,
                        "missing_amount": item.base_amount - available,
                    }
                )
        if shortages:
            return OperationResult(
                False,
                Code.INSUFFICIENT_STOCK,
                "库存不足",
                data={
                    "items": [item.to_dict() for item in normalized],
                    "shortages": shortages,
                },
            )
        return OperationResult(
            True,
            Code.OK,
            "库存充足",
            data={"items": [item.to_dict() for item in normalized]},
        )

    # ------------------------------------------------------------------
    # Reservation lifecycle
    # ------------------------------------------------------------------
    def reserve_stock(
        self,
        *,
        order_id: str,
        user_id: str,
        items: Iterable[Mapping[str, Any]],
    ) -> OperationResult:
        try:
            order_id = require_nonempty_text("order_id", order_id)
            user_id = require_nonempty_text("user_id", user_id)
        except ValueError as exc:
            code = (
                Code.INVALID_ORDER_ID
                if "order_id" in str(exc)
                else Code.INVALID_USER_ID
            )
            return OperationResult(False, code, str(exc))

        try:
            # Parse the immutable payload first. A retry must not be rejected
            # just because the live catalog changed after the first reserve.
            normalized = self._normalize_items(items, validate_catalog=False)
        except BusinessError as exc:
            return OperationResult(
                False,
                exc.code,
                exc.message,
                order_id=order_id,
                data=exc.data,
            )

        snapshot_hash = self._snapshot_hash(normalized)
        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                existing = conn.execute(
                    "SELECT * FROM reservations WHERE order_id = ?",
                    (order_id,),
                ).fetchone()
                if existing:
                    if (existing["snapshot_hash"] != snapshot_hash
                            or existing["user_id"] != user_id):
                        return OperationResult(
                            False,
                            Code.ORDER_CONFLICT,
                            "同一 order_id 提交了不同的用户或订单快照",
                            order_id=order_id,
                            stock_deducted=bool(existing["stock_deducted"]),
                            reservation_status=existing["status"],
                            data={"reservation": self._reservation_data(conn, order_id)},
                        )
                    if existing["status"] == "RESERVED":
                        return OperationResult(
                            True,
                            Code.ALREADY_RESERVED,
                            "订单已经预留，本次返回原结果",
                            order_id=order_id,
                            reservation_status="RESERVED",
                            data={"reservation": self._reservation_data(conn, order_id)},
                        )
                    if existing["status"] == "SETTLED":
                        return OperationResult(
                            False,
                            Code.STOCK_ALREADY_DEDUCTED,
                            "订单已经结算，不能重新预留",
                            order_id=order_id,
                            stock_deducted=bool(existing["stock_deducted"]),
                            reservation_status="SETTLED",
                            data={"reservation": self._reservation_data(conn, order_id)},
                        )
                    return OperationResult(
                        False,
                        Code.ORDER_CONFLICT,
                        "订单预留已经释放，不能重新激活",
                        order_id=order_id,
                        reservation_status="RELEASED",
                        data={"reservation": self._reservation_data(conn, order_id)},
                    )

                # Only a new reservation is checked against live master data.
                for item in normalized:
                    self._validate_current_snapshot(item)
                rows = self._load_inventory_rows(conn, normalized)
                shortages: list[dict[str, Any]] = []
                for item in normalized:
                    row = rows.get(item.ingredient_id)
                    if row is None:
                        return OperationResult(
                            False,
                            Code.INGREDIENT_NOT_FOUND,
                            "食材库存记录不存在",
                            order_id=order_id,
                            data={"ingredient_id": item.ingredient_id},
                        )
                    if row["unit"] != item.unit:
                        return OperationResult(
                            False,
                            Code.UNIT_MISMATCH,
                            "库存单位与订单快照单位不一致",
                            order_id=order_id,
                            data={
                                "ingredient_id": item.ingredient_id,
                                "snapshot_unit": item.unit,
                                "inventory_unit": row["unit"],
                            },
                        )
                    if not bool(row["enabled"]):
                        return OperationResult(
                            False,
                            Code.INGREDIENT_DISABLED,
                            "食材已停用，不能创建新预留",
                            order_id=order_id,
                            data={"ingredient_id": item.ingredient_id},
                        )
                    available = int(row["stock_qty"]) - int(row["reserved_qty"])
                    if available < item.base_amount:
                        shortages.append(
                            {
                                "ingredient_id": item.ingredient_id,
                                "unit": item.unit,
                                "required_amount": item.base_amount,
                                "available_amount": available,
                                "missing_amount": item.base_amount - available,
                            }
                        )
                if shortages:
                    return OperationResult(
                        False,
                        Code.INSUFFICIENT_STOCK,
                        "库存不足，未创建任何预留",
                        order_id=order_id,
                        data={"shortages": shortages},
                    )

                conn.execute(
                    """
                    INSERT INTO reservations
                        (order_id, user_id, status, snapshot_hash,
                         stock_deducted, created_at, updated_at)
                    VALUES (?, ?, 'RESERVED', ?, 0, ?, ?)
                    """,
                    (order_id, user_id, snapshot_hash, now, now),
                )
                for item in normalized:
                    conn.execute(
                        """
                        INSERT INTO reservation_items
                            (order_id, ingredient_id, servings, amount_per_serving,
                             unit, base_amount, consumed_amount, ingredient_version,
                             recipe_version)
                        VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            order_id,
                            item.ingredient_id,
                            item.servings,
                            item.amount_per_serving,
                            item.unit,
                            item.base_amount,
                            item.ingredient_version,
                            item.recipe_version,
                        ),
                    )
                    conn.execute(
                        """
                        UPDATE inventory
                        SET reserved_qty = reserved_qty + ?,
                            updated_at = ?
                        WHERE ingredient_id = ?
                        """,
                        (item.base_amount, now, item.ingredient_id),
                    )
                self._append_event(
                    conn,
                    order_id,
                    "RESERVED",
                    {"items": [item.to_dict() for item in normalized]},
                )
                return OperationResult(
                    True,
                    Code.RESERVED,
                    "库存预留成功",
                    order_id=order_id,
                    reservation_status="RESERVED",
                    data={"reservation": self._reservation_data(conn, order_id)},
                )
        except BusinessError as exc:
            return OperationResult(
                False, exc.code, exc.message, order_id=order_id, data=exc.data,
            )
        except sqlite3.OperationalError as exc:
            return self._sqlite_error(exc, order_id=order_id)
        except sqlite3.Error as exc:
            return self._sqlite_error(exc, order_id=order_id)

    def get_reservation(self, order_id: str) -> OperationResult:
        try:
            order_id = require_nonempty_text("order_id", order_id)
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_ORDER_ID, str(exc))
        with self.db.reader() as conn:
            reservation = self._reservation_data(conn, order_id)
        if reservation is None:
            return OperationResult(
                False,
                Code.NO_ACTIVE_RESERVATION,
                "订单没有预留记录",
                order_id=order_id,
                reservation_status="NONE",
            )
        return OperationResult(
            True,
            Code.OK,
            "预留记录查询成功",
            order_id=order_id,
            stock_deducted=bool(reservation["stock_deducted"]),
            reservation_status=reservation["status"],
            data={"reservation": reservation},
        )

    def release_reservation(self, order_id: str) -> OperationResult:
        try:
            order_id = require_nonempty_text("order_id", order_id)
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_ORDER_ID, str(exc))
        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                reservation = conn.execute(
                    "SELECT * FROM reservations WHERE order_id = ?",
                    (order_id,),
                ).fetchone()
                if reservation is None:
                    return OperationResult(
                        True,
                        Code.NO_ACTIVE_RESERVATION,
                        "没有预留记录，也没有实际扣库",
                        order_id=order_id,
                        released=False,
                        stock_deducted=False,
                        reservation_status="NONE",
                    )
                if reservation["status"] == "RELEASED":
                    return OperationResult(
                        True,
                        Code.ALREADY_RELEASED,
                        "预留此前已经释放",
                        order_id=order_id,
                        released=False,
                        stock_deducted=False,
                        reservation_status="RELEASED",
                        data={"reservation": self._reservation_data(conn, order_id)},
                    )
                if reservation["status"] == "SETTLED":
                    return OperationResult(
                        False,
                        Code.STOCK_ALREADY_DEDUCTED,
                        "订单已经结算，不能再按预留释放",
                        order_id=order_id,
                        released=False,
                        stock_deducted=bool(reservation["stock_deducted"]),
                        reservation_status="SETTLED",
                        data={"reservation": self._reservation_data(conn, order_id)},
                    )

                items = conn.execute(
                    "SELECT * FROM reservation_items WHERE order_id = ?",
                    (order_id,),
                ).fetchall()
                for item in items:
                    conn.execute(
                        """
                        UPDATE inventory
                        SET reserved_qty = reserved_qty - ?,
                            updated_at = ?
                        WHERE ingredient_id = ?
                          AND reserved_qty >= ?
                        """,
                        (
                            item["base_amount"],
                            now,
                            item["ingredient_id"],
                            item["base_amount"],
                        ),
                    )
                    if conn.execute("SELECT changes()").fetchone()[0] != 1:
                        raise sqlite3.IntegrityError(
                            f"reserved_qty is inconsistent for {item['ingredient_id']}"
                        )
                conn.execute(
                    """
                    UPDATE reservations
                    SET status = 'RELEASED', updated_at = ?
                    WHERE order_id = ?
                    """,
                    (now, order_id),
                )
                self._append_event(
                    conn,
                    order_id,
                    "RELEASED",
                    {"released_items": [dict(item) for item in items]},
                )
                return OperationResult(
                    True,
                    Code.RELEASED,
                    "预留已完整释放",
                    order_id=order_id,
                    released=True,
                    stock_deducted=False,
                    reservation_status="RELEASED",
                    data={"reservation": self._reservation_data(conn, order_id)},
                )
        except sqlite3.OperationalError as exc:
            return self._sqlite_error(exc, order_id=order_id)
        except sqlite3.Error as exc:
            return self._sqlite_error(exc, order_id=order_id)

    def settle_consumption(
        self,
        *,
        order_id: str,
        actual_items: Iterable[Mapping[str, Any]] | None = None,
    ) -> OperationResult:
        try:
            order_id = require_nonempty_text("order_id", order_id)
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_ORDER_ID, str(exc))
        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                reservation = conn.execute(
                    "SELECT * FROM reservations WHERE order_id = ?",
                    (order_id,),
                ).fetchone()
                if reservation is None:
                    return OperationResult(
                        False,
                        Code.NO_ACTIVE_RESERVATION,
                        "没有可结算的预留记录",
                        order_id=order_id,
                        stock_deducted=False,
                        reservation_status="NONE",
                    )
                if reservation["status"] == "SETTLED":
                    return OperationResult(
                        True,
                        Code.ALREADY_SETTLED,
                        "订单已经结算，本次未重复扣库",
                        order_id=order_id,
                        stock_deducted=bool(reservation["stock_deducted"]),
                        reservation_status="SETTLED",
                        data={"reservation": self._reservation_data(conn, order_id)},
                    )
                if reservation["status"] == "RELEASED":
                    return OperationResult(
                        False,
                        Code.RESERVATION_RELEASED,
                        "订单预留已经释放，不能继续结算",
                        order_id=order_id,
                        stock_deducted=False,
                        reservation_status="RELEASED",
                        data={"reservation": self._reservation_data(conn, order_id)},
                    )

                reserved_rows = conn.execute(
                    "SELECT * FROM reservation_items WHERE order_id = ?",
                    (order_id,),
                ).fetchall()
                reserved_by_id = {row["ingredient_id"]: row for row in reserved_rows}
                consumed = self._normalize_actual_consumption(
                    actual_items,
                    reserved_by_id,
                )
                if sum(consumed.values()) <= 0:
                    return OperationResult(
                        False,
                        Code.INVALID_CONSUMPTION,
                        "实际消耗总量必须大于零；未消耗时应调用 releaseReservation",
                        order_id=order_id,
                        reservation_status="RESERVED",
                    )

                details: list[dict[str, Any]] = []
                for item in reserved_rows:
                    ingredient_id = item["ingredient_id"]
                    actual = consumed.get(ingredient_id, 0)
                    inventory = conn.execute(
                        "SELECT * FROM inventory WHERE ingredient_id = ?",
                        (ingredient_id,),
                    ).fetchone()
                    if inventory is None:
                        raise sqlite3.IntegrityError(
                            f"inventory missing for reserved ingredient {ingredient_id}"
                        )
                    base_amount = int(item["base_amount"])
                    if int(inventory["reserved_qty"]) < base_amount:
                        raise sqlite3.IntegrityError(
                            f"reserved_qty inconsistent for {ingredient_id}"
                        )
                    before_qty = int(inventory["stock_qty"])
                    after_qty = before_qty - actual
                    if after_qty < 0:
                        raise sqlite3.IntegrityError(
                            f"stock_qty would become negative for {ingredient_id}"
                        )
                    conn.execute(
                        """
                        UPDATE inventory
                        SET stock_qty = ?,
                            reserved_qty = reserved_qty - ?,
                            updated_at = ?
                        WHERE ingredient_id = ?
                        """,
                        (after_qty, base_amount, now, ingredient_id),
                    )
                    conn.execute(
                        """
                        UPDATE reservation_items
                        SET consumed_amount = ?
                        WHERE reservation_item_id = ?
                        """,
                        (actual, item["reservation_item_id"]),
                    )
                    if actual > 0:
                        conn.execute(
                            """
                            INSERT INTO inventory_ledger
                                (ingredient_id, change_type, delta_qty,
                                 before_qty, after_qty, order_id, request_id,
                                 operator, reason, created_at)
                            VALUES (?, 'SALE', ?, ?, ?, ?, NULL, NULL, ?, ?)
                            """,
                            (
                                ingredient_id,
                                -actual,
                                before_qty,
                                after_qty,
                                order_id,
                                "订单结算实际消耗",
                                now,
                            ),
                        )
                    details.append(
                        {
                            "ingredient_id": ingredient_id,
                            "unit": item["unit"],
                            "reserved_amount": base_amount,
                            "consumed_amount": actual,
                            "released_amount": base_amount - actual,
                            "before_qty": before_qty,
                            "after_qty": after_qty,
                        }
                    )

                conn.execute(
                    """
                    UPDATE reservations
                    SET status = 'SETTLED', stock_deducted = 1, updated_at = ?
                    WHERE order_id = ?
                    """,
                    (now, order_id),
                )
                self._append_event(
                    conn,
                    order_id,
                    "SETTLED",
                    {"items": details},
                )
                return OperationResult(
                    True,
                    Code.SETTLED,
                    "实际消耗已扣库，剩余预留已释放",
                    order_id=order_id,
                    released=False,
                    stock_deducted=True,
                    reservation_status="SETTLED",
                    data={
                        "items": details,
                        "reservation": self._reservation_data(conn, order_id),
                    },
                )
        except BusinessError as exc:
            return OperationResult(
                False,
                exc.code,
                exc.message,
                order_id=order_id,
                data=exc.data,
            )
        except sqlite3.OperationalError as exc:
            return self._sqlite_error(exc, order_id=order_id)
        except sqlite3.Error as exc:
            return self._sqlite_error(exc, order_id=order_id)

    # ------------------------------------------------------------------
    # Restock and adjustments
    # ------------------------------------------------------------------
    def restock(
        self,
        *,
        request_id: str,
        ingredient_id: str,
        qty: int,
        operator: str,
    ) -> OperationResult:
        try:
            request_id = require_nonempty_text("request_id", request_id)
            ingredient_id = require_nonempty_text("ingredient_id", ingredient_id)
            operator = require_nonempty_text("operator", operator)
            qty = require_plain_int("qty", qty, minimum=1)
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_QUANTITY, str(exc))

        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                prior = conn.execute(
                    "SELECT * FROM inventory_ledger WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                if prior:
                    return OperationResult(
                        True,
                        Code.ALREADY_APPLIED,
                        "该补货请求已经处理",
                        data={"ledger": dict(prior)},
                    )
                inventory = conn.execute(
                    "SELECT * FROM inventory WHERE ingredient_id = ?",
                    (ingredient_id,),
                ).fetchone()
                if inventory is None:
                    return OperationResult(
                        False,
                        Code.INGREDIENT_NOT_FOUND,
                        "食材库存记录不存在",
                        data={"ingredient_id": ingredient_id},
                    )
                before_qty = int(inventory["stock_qty"])
                after_qty = before_qty + qty
                conn.execute(
                    """
                    UPDATE inventory
                    SET stock_qty = ?, updated_at = ?
                    WHERE ingredient_id = ?
                    """,
                    (after_qty, now, ingredient_id),
                )
                cursor = conn.execute(
                    """
                    INSERT INTO inventory_ledger
                        (ingredient_id, change_type, delta_qty, before_qty,
                         after_qty, request_id, operator, reason, created_at)
                    VALUES (?, 'RESTOCK', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ingredient_id,
                        qty,
                        before_qty,
                        after_qty,
                        request_id,
                        operator,
                        "机器维护补货",
                        now,
                    ),
                )
                return OperationResult(
                    True,
                    Code.OK,
                    "补货成功",
                    data={
                        "ledger_id": cursor.lastrowid,
                        "ingredient_id": ingredient_id,
                        "unit": inventory["unit"],
                        "before_qty": before_qty,
                        "after_qty": after_qty,
                    },
                )
        except sqlite3.OperationalError as exc:
            return self._sqlite_error(exc)
        except sqlite3.Error as exc:
            return self._sqlite_error(exc)

    def adjust_stock(
        self,
        *,
        request_id: str,
        ingredient_id: str,
        delta_qty: int,
        operator: str,
        reason: str,
    ) -> OperationResult:
        try:
            request_id = require_nonempty_text("request_id", request_id)
            ingredient_id = require_nonempty_text("ingredient_id", ingredient_id)
            operator = require_nonempty_text("operator", operator)
            reason = require_nonempty_text("reason", reason)
            if type(delta_qty) is not int or delta_qty == 0:
                raise ValueError("delta_qty must be a non-zero integer")
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_QUANTITY, str(exc))

        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                prior = conn.execute(
                    "SELECT * FROM inventory_ledger WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                if prior:
                    return OperationResult(
                        True,
                        Code.ALREADY_APPLIED,
                        "该库存调整请求已经处理",
                        data={"ledger": dict(prior)},
                    )
                inventory = conn.execute(
                    "SELECT * FROM inventory WHERE ingredient_id = ?",
                    (ingredient_id,),
                ).fetchone()
                if inventory is None:
                    return OperationResult(
                        False,
                        Code.INGREDIENT_NOT_FOUND,
                        "食材库存记录不存在",
                        data={"ingredient_id": ingredient_id},
                    )
                before_qty = int(inventory["stock_qty"])
                reserved_qty = int(inventory["reserved_qty"])
                after_qty = before_qty + delta_qty
                if after_qty < reserved_qty:
                    return OperationResult(
                        False,
                        Code.INSUFFICIENT_UNRESERVED_STOCK,
                        "调整后的库存不能低于已预留数量",
                        data={
                            "ingredient_id": ingredient_id,
                            "before_qty": before_qty,
                            "reserved_qty": reserved_qty,
                            "requested_delta": delta_qty,
                        },
                    )
                conn.execute(
                    """
                    UPDATE inventory
                    SET stock_qty = ?, updated_at = ?
                    WHERE ingredient_id = ?
                    """,
                    (after_qty, now, ingredient_id),
                )
                cursor = conn.execute(
                    """
                    INSERT INTO inventory_ledger
                        (ingredient_id, change_type, delta_qty, before_qty,
                         after_qty, request_id, operator, reason, created_at)
                    VALUES (?, 'ADJUST', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ingredient_id,
                        delta_qty,
                        before_qty,
                        after_qty,
                        request_id,
                        operator,
                        reason,
                        now,
                    ),
                )
                return OperationResult(
                    True,
                    Code.OK,
                    "库存调整成功",
                    data={
                        "ledger_id": cursor.lastrowid,
                        "ingredient_id": ingredient_id,
                        "unit": inventory["unit"],
                        "before_qty": before_qty,
                        "after_qty": after_qty,
                        "delta_qty": delta_qty,
                    },
                )
        except sqlite3.OperationalError as exc:
            return self._sqlite_error(exc)
        except sqlite3.Error as exc:
            return self._sqlite_error(exc)

    def get_ledger(
        self,
        *,
        ingredient_id: str | None = None,
        order_id: str | None = None,
        limit: int = 100,
    ) -> OperationResult:
        try:
            limit = require_plain_int("limit", limit, minimum=1)
        except ValueError as exc:
            return OperationResult(False, Code.INVALID_QUANTITY, str(exc))
        clauses: list[str] = []
        params: list[Any] = []
        if ingredient_id:
            clauses.append("ingredient_id = ?")
            params.append(ingredient_id)
        if order_id:
            clauses.append("order_id = ?")
            params.append(order_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self.db.reader() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM inventory_ledger
                {where}
                ORDER BY ledger_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return OperationResult(
            True,
            Code.OK,
            "库存流水查询成功",
            data={"items": [dict(row) for row in rows]},
        )

    # ------------------------------------------------------------------
    # User analytics
    # ------------------------------------------------------------------
    def record_completed_sale(
        self,
        *,
        order_id: str,
        user_id: str,
        drink_id: str,
        amount_cents: int,
        sold_at: str | None = None,
    ) -> OperationResult:
        try:
            order_id = require_nonempty_text("order_id", order_id)
            user_id = require_nonempty_text("user_id", user_id)
            drink_id = require_nonempty_text("drink_id", drink_id)
            amount_cents = require_plain_int(
                "amount_cents", amount_cents, minimum=0
            )
            sold_at = normalize_iso_utc(sold_at or utc_now_iso(), "sold_at")
        except ValueError as exc:
            code = Code.INVALID_TIMESTAMP if "sold_at" in str(exc) else Code.INVALID_QUANTITY
            return OperationResult(False, code, str(exc))

        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                existing = conn.execute(
                    "SELECT * FROM sale_facts WHERE order_id = ?",
                    (order_id,),
                ).fetchone()
                if existing:
                    same = (
                        existing["user_id"] == user_id
                        and existing["drink_id"] == drink_id
                        and int(existing["amount_cents"]) == amount_cents
                        and existing["sold_at"] == sold_at
                    )
                    return OperationResult(
                        True if same else False,
                        Code.ALREADY_RECORDED if same else Code.ORDER_CONFLICT,
                        "销售事实已经记录" if same else "同一订单的销售事实不一致",
                        order_id=order_id,
                        data={"sale": dict(existing)},
                    )
                conn.execute(
                    """
                    INSERT INTO sale_facts
                        (order_id, user_id, drink_id, amount_cents, sold_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (order_id, user_id, drink_id, amount_cents, sold_at, now),
                )
                return OperationResult(
                    True,
                    Code.OK,
                    "销售事实记录成功",
                    order_id=order_id,
                    data={
                        "sale": {
                            "order_id": order_id,
                            "user_id": user_id,
                            "drink_id": drink_id,
                            "amount_cents": amount_cents,
                            "sold_at": sold_at,
                        }
                    },
                )
        except sqlite3.OperationalError as exc:
            return self._sqlite_error(exc, order_id=order_id)
        except sqlite3.Error as exc:
            return self._sqlite_error(exc, order_id=order_id)

    def get_user_summary(
        self,
        *,
        user_id: str,
        start: str | None = None,
        end: str | None = None,
    ) -> OperationResult:
        try:
            user_id = require_nonempty_text("user_id", user_id)
            if start:
                start = normalize_iso_utc(start, "start")
            if end:
                end = normalize_iso_utc(end, "end")
        except ValueError as exc:
            code = (
                Code.INVALID_TIMESTAMP
                if "start" in str(exc) or "end" in str(exc)
                else Code.INVALID_USER_ID
            )
            return OperationResult(False, code, str(exc))
        clauses = ["user_id = ?"]
        params: list[Any] = [user_id]
        if start:
            clauses.append("sold_at >= ?")
            params.append(start)
        if end:
            clauses.append("sold_at <= ?")
            params.append(end)
        with self.db.reader() as conn:
            rows = conn.execute(
                f"""
                SELECT order_id, drink_id, amount_cents, sold_at
                FROM sale_facts
                WHERE {' AND '.join(clauses)}
                ORDER BY sold_at DESC
                """,
                params,
            ).fetchall()
        if not rows:
            return OperationResult(
                True,
                Code.NO_DATA,
                "时间范围内没有购买记录",
                data={
                    "user_id": user_id,
                    "buy_count": 0,
                    "favorite_drink": None,
                    "last_buy_at": None,
                    "total_amount_cents": 0,
                },
            )
        counts: dict[str, int] = {}
        latest_by_drink: dict[str, str] = {}
        for row in rows:
            drink_id = row["drink_id"]
            counts[drink_id] = counts.get(drink_id, 0) + 1
            latest_by_drink[drink_id] = max(
                latest_by_drink.get(drink_id, ""),
                row["sold_at"],
            )
        favorite = sorted(
            counts,
            key=lambda drink: (-counts[drink], _descending_key(latest_by_drink[drink]), drink),
        )[0]
        return OperationResult(
            True,
            Code.OK,
            "用户购买统计成功",
            data={
                "user_id": user_id,
                "buy_count": len(rows),
                "favorite_drink": favorite,
                "last_buy_at": rows[0]["sold_at"],
                "total_amount_cents": sum(int(row["amount_cents"]) for row in rows),
                "drink_counts": counts,
            },
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _normalize_items(
        self, items: Iterable[Mapping[str, Any]], *, validate_catalog: bool = True
    ) -> list[NormalizedItem]:
        if items is None:
            raise BusinessError(Code.INVALID_SNAPSHOT, "items is required")
        parsed: list[SnapshotItem] = []
        try:
            for raw in items:
                parsed.append(SnapshotItem.from_mapping(raw))
        except (TypeError, ValueError) as exc:
            raise BusinessError(Code.INVALID_SNAPSHOT, str(exc)) from exc
        if not parsed:
            raise BusinessError(Code.INVALID_SNAPSHOT, "items must not be empty")

        aggregated: dict[str, dict[str, Any]] = {}
        for item in parsed:
            if validate_catalog:
                self._validate_current_snapshot(item)

            base_amount = item.servings * item.amount_per_serving
            if type(base_amount) is not int or base_amount <= 0:
                raise BusinessError(
                    Code.INVALID_SNAPSHOT,
                    "换算后的基础用量必须是正整数",
                    ingredient_id=item.ingredient_id,
                )
            signature = (
                item.amount_per_serving,
                item.unit,
                item.ingredient_version,
                item.recipe_version,
            )
            if item.ingredient_id in aggregated:
                group = aggregated[item.ingredient_id]
                if group["signature"] != signature:
                    raise BusinessError(
                        Code.INVALID_SNAPSHOT,
                        "同一食材在订单中出现了不一致的快照参数",
                        ingredient_id=item.ingredient_id,
                    )
                group["servings"] += item.servings
                group["base_amount"] += base_amount
            else:
                aggregated[item.ingredient_id] = {
                    "ingredient_id": item.ingredient_id,
                    "servings": item.servings,
                    "amount_per_serving": item.amount_per_serving,
                    "unit": item.unit,
                    "base_amount": base_amount,
                    "ingredient_version": item.ingredient_version,
                    "recipe_version": item.recipe_version,
                    "signature": signature,
                }

        normalized: list[NormalizedItem] = []
        for ingredient_id in sorted(aggregated):
            group = aggregated[ingredient_id]
            normalized.append(
                NormalizedItem(
                    ingredient_id=group["ingredient_id"],
                    servings=group["servings"],
                    amount_per_serving=group["amount_per_serving"],
                    unit=group["unit"],
                    base_amount=group["base_amount"],
                    ingredient_version=group["ingredient_version"],
                    recipe_version=group["recipe_version"],
                )
            )
        return normalized

    def _validate_current_snapshot(self, item: SnapshotItem | NormalizedItem) -> None:
        current = self.catalog.get(item.ingredient_id)
        if current is None:
            raise BusinessError(Code.INGREDIENT_NOT_FOUND, "食材主数据不存在",
                                ingredient_id=item.ingredient_id)
        if not current.enabled:
            raise BusinessError(Code.INGREDIENT_DISABLED, "食材已停用",
                                ingredient_id=item.ingredient_id)
        if item.ingredient_version > current.version:
            raise BusinessError(
                Code.INVALID_SNAPSHOT, "ingredient_version 晚于食材端当前版本",
                ingredient_id=item.ingredient_id,
                snapshot_version=item.ingredient_version, current_version=current.version,
            )
        if item.unit != current.unit:
            raise BusinessError(
                Code.UNIT_MISMATCH, "订单快照单位与食材主数据不一致",
                ingredient_id=item.ingredient_id, snapshot_unit=item.unit, current_unit=current.unit,
            )
        if (item.ingredient_version == current.version
                and item.amount_per_serving != current.amount_per_serving):
            raise BusinessError(
                Code.INVALID_SNAPSHOT, "当前版本的 amount_per_serving 与食材主数据不一致",
                ingredient_id=item.ingredient_id,
                snapshot_amount_per_serving=item.amount_per_serving,
                current_amount_per_serving=current.amount_per_serving,
            )

    def _snapshot_hash(self, items: Sequence[NormalizedItem]) -> str:
        payload = [item.to_dict() for item in items]
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _load_inventory_rows(
        self,
        conn: sqlite3.Connection,
        items: Sequence[NormalizedItem],
    ) -> dict[str, sqlite3.Row]:
        ids = [item.ingredient_id for item in items]
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM inventory WHERE ingredient_id IN ({placeholders})",
            ids,
        ).fetchall()
        return {row["ingredient_id"]: row for row in rows}

    def _normalize_actual_consumption(
        self,
        actual_items: Iterable[Mapping[str, Any]] | None,
        reserved_by_id: Mapping[str, sqlite3.Row],
    ) -> dict[str, int]:
        if actual_items is None:
            return {
                ingredient_id: int(row["base_amount"])
                for ingredient_id, row in reserved_by_id.items()
            }

        consumed: dict[str, int] = {}
        try:
            for raw in actual_items:
                if not isinstance(raw, Mapping):
                    raise ValueError("each actual item must be an object")
                ingredient_id = require_nonempty_text(
                    "ingredient_id", raw.get("ingredient_id")
                )
                amount = require_plain_int(
                    "consumed_amount", raw.get("consumed_amount"), minimum=0
                )
                unit = require_nonempty_text("unit", raw.get("unit"))
                if ingredient_id not in reserved_by_id:
                    raise BusinessError(
                        Code.INVALID_CONSUMPTION,
                        "实际消耗包含订单未预留的食材",
                        ingredient_id=ingredient_id,
                    )
                reserved = reserved_by_id[ingredient_id]
                if unit != reserved["unit"]:
                    raise BusinessError(
                        Code.UNIT_MISMATCH,
                        "实际消耗单位与预留快照不一致",
                        ingredient_id=ingredient_id,
                        actual_unit=unit,
                        reserved_unit=reserved["unit"],
                    )
                consumed[ingredient_id] = consumed.get(ingredient_id, 0) + amount
        except (TypeError, ValueError) as exc:
            raise BusinessError(Code.INVALID_CONSUMPTION, str(exc)) from exc

        for ingredient_id, amount in consumed.items():
            reserved_amount = int(reserved_by_id[ingredient_id]["base_amount"])
            if amount > reserved_amount:
                raise BusinessError(
                    Code.CONSUMPTION_EXCEEDS_RESERVATION,
                    "实际消耗不能超过订单预留量",
                    ingredient_id=ingredient_id,
                    consumed_amount=amount,
                    reserved_amount=reserved_amount,
                )
        return consumed

    def _reservation_data(
        self, conn: sqlite3.Connection, order_id: str
    ) -> dict[str, Any] | None:
        header = conn.execute(
            "SELECT * FROM reservations WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if header is None:
            return None
        items = conn.execute(
            """
            SELECT *
            FROM reservation_items
            WHERE order_id = ?
            ORDER BY ingredient_id
            """,
            (order_id,),
        ).fetchall()
        return {
            "order_id": header["order_id"],
            "user_id": header["user_id"],
            "status": header["status"],
            "snapshot_hash": header["snapshot_hash"],
            "stock_deducted": bool(header["stock_deducted"]),
            "created_at": header["created_at"],
            "updated_at": header["updated_at"],
            "items": [dict(item) for item in items],
        }

    def _append_event(
        self,
        conn: sqlite3.Connection,
        order_id: str,
        event_type: str,
        details: Mapping[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO reservation_events
                (order_id, event_type, details_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                order_id,
                event_type,
                json.dumps(details, ensure_ascii=False, sort_keys=True),
                utc_now_iso(),
            ),
        )

    @staticmethod
    def _inventory_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "ingredient_id": row["ingredient_id"],
            "display_name": row["display_name"],
            "unit": row["unit"],
            "stock_qty": int(row["stock_qty"]),
            "reserved_qty": int(row["reserved_qty"]),
            "available_qty": int(row["available_qty"]),
            "safety_stock": int(row["safety_stock"]),
            "enabled": bool(row["enabled"]),
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _sqlite_error(
        exc: sqlite3.Error, *, order_id: str | None = None
    ) -> OperationResult:
        text = str(exc).lower()
        if "locked" in text or "busy" in text:
            return OperationResult(
                False,
                Code.CONFLICT_RETRY,
                "数据库并发冲突，请使用相同幂等键重试",
                order_id=order_id,
            )
        return OperationResult(
            False,
            Code.SYSTEM_ERROR,
            f"数据库操作失败: {exc}",
            order_id=order_id,
        )


def _descending_key(value: str) -> tuple[int, ...]:
    """Return a key that sorts strings descending under ascending sort."""

    return tuple(-ord(ch) for ch in value)

