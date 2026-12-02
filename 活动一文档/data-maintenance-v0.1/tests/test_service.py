from __future__ import annotations

import shutil
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from data_maintenance.catalog import IngredientCatalog
from data_maintenance.errors import Code
from data_maintenance.service import DataMaintenanceService


class DataMaintenanceServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        temp_root = Path(__file__).with_name("tmp")
        temp_root.mkdir(exist_ok=True)
        self.case_dir = temp_root / uuid.uuid4().hex
        self.case_dir.mkdir()
        self.db_path = self.case_dir / "test.sqlite3"
        self.catalog = IngredientCatalog(
            [
                {
                    "ingredient_id": "COFFEE",
                    "name": "咖啡液",
                    "unit": "ml",
                    "amount_per_serving": 30,
                    "version": 1,
                    "enabled": True,
                },
                {
                    "ingredient_id": "PEARL",
                    "name": "珍珠",
                    "unit": "g",
                    "amount_per_serving": 20,
                    "version": 1,
                    "enabled": True,
                },
                {
                    "ingredient_id": "DISABLED",
                    "name": "停用食材",
                    "unit": "个",
                    "amount_per_serving": 1,
                    "version": 1,
                    "enabled": False,
                },
            ]
        )
        self.service = DataMaintenanceService(self.db_path, self.catalog)
        result = self.service.seed_inventory(
            [
                {
                    "ingredient_id": "COFFEE",
                    "display_name": "咖啡液",
                    "unit": "ml",
                    "stock_qty": 100,
                    "safety_stock": 20,
                },
                {
                    "ingredient_id": "PEARL",
                    "display_name": "珍珠",
                    "unit": "g",
                    "stock_qty": 50,
                    "safety_stock": 10,
                },
                {
                    "ingredient_id": "DISABLED",
                    "display_name": "停用食材",
                    "unit": "个",
                    "stock_qty": 10,
                    "safety_stock": 1,
                    "enabled": False,
                },
            ],
            overwrite=True,
        )
        self.assertTrue(result.success, result.message)

    def tearDown(self) -> None:
        shutil.rmtree(self.case_dir, ignore_errors=True)

    def item(
        self,
        ingredient_id: str = "COFFEE",
        servings: int = 2,
        amount_per_serving: int = 30,
        unit: str = "ml",
        version: int = 1,
    ) -> dict:
        return {
            "ingredient_id": ingredient_id,
            "servings": servings,
            "amount_per_serving": amount_per_serving,
            "unit": unit,
            "ingredient_version": version,
            "recipe_version": 1,
        }

    def reserve(self, order_id: str = "ORDER-1", items=None):
        return self.service.reserve_stock(
            order_id=order_id,
            user_id="USER-1",
            items=items or [self.item()],
        )

    def inventory(self, ingredient_id: str) -> dict:
        result = self.service.get_available_stock(ingredient_id)
        self.assertTrue(result.success, result.message)
        return result.data["item"]

    def test_reserve_is_atomic_and_idempotent(self) -> None:
        first = self.reserve()
        self.assertTrue(first.success)
        self.assertEqual(Code.RESERVED, first.code)
        coffee = self.inventory("COFFEE")
        self.assertEqual(100, coffee["stock_qty"])
        self.assertEqual(60, coffee["reserved_qty"])
        self.assertEqual(40, coffee["available_qty"])

        duplicate = self.reserve()
        self.assertTrue(duplicate.success)
        self.assertEqual(Code.ALREADY_RESERVED, duplicate.code)
        self.assertEqual(60, self.inventory("COFFEE")["reserved_qty"])

        conflict = self.reserve(items=[self.item(servings=1)])
        self.assertFalse(conflict.success)
        self.assertEqual(Code.ORDER_CONFLICT, conflict.code)
        self.assertEqual(60, self.inventory("COFFEE")["reserved_qty"])

    def test_insufficient_stock_rolls_back_every_item(self) -> None:
        result = self.reserve(
            items=[
                self.item(servings=4),
                self.item("PEARL", servings=3, amount_per_serving=20, unit="g"),
            ]
        )
        self.assertFalse(result.success)
        self.assertEqual(Code.INSUFFICIENT_STOCK, result.code)
        self.assertEqual(2, len(result.data["shortages"]))
        self.assertEqual(0, self.inventory("COFFEE")["reserved_qty"])
        self.assertEqual(0, self.inventory("PEARL")["reserved_qty"])

    def test_concurrent_requests_cannot_oversell_last_serving(self) -> None:
        self.service.adjust_stock(
            request_id="MAKE-ONE-SERVING",
            ingredient_id="COFFEE",
            delta_qty=-70,
            operator="admin",
            reason="concurrency test",
        )
        barrier = threading.Barrier(2)

        def attempt(order_id: str):
            barrier.wait(timeout=5)
            return self.reserve(order_id, [self.item(servings=1)])

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, ["CONCURRENT-A", "CONCURRENT-B"]))

        codes = sorted(result.code for result in results)
        self.assertEqual([Code.INSUFFICIENT_STOCK, Code.RESERVED], codes)
        coffee = self.inventory("COFFEE")
        self.assertEqual(30, coffee["reserved_qty"])
        self.assertEqual(0, coffee["available_qty"])

    def test_snapshot_validation_and_old_version_acceptance(self) -> None:
        invalid_servings = self.reserve(
            "INVALID-1", [self.item(servings=0)]
        )
        self.assertEqual(Code.INVALID_SNAPSHOT, invalid_servings.code)

        unit_mismatch = self.reserve(
            "INVALID-2", [self.item(unit="g")]
        )
        self.assertEqual(Code.UNIT_MISMATCH, unit_mismatch.code)

        changed_current = self.reserve(
            "INVALID-3", [self.item(amount_per_serving=10)]
        )
        self.assertEqual(Code.INVALID_SNAPSHOT, changed_current.code)

        self.catalog.upsert(
            {
                "ingredient_id": "COFFEE",
                "name": "咖啡液",
                "unit": "ml",
                "amount_per_serving": 40,
                "version": 2,
                "enabled": True,
            }
        )
        old_snapshot = self.reserve(
            "SNAPSHOT-OLD",
            [self.item(servings=1, amount_per_serving=30, version=1)],
        )
        self.assertTrue(old_snapshot.success, old_snapshot.message)
        self.assertEqual(Code.RESERVED, old_snapshot.code)

    def test_duplicate_ingredient_is_aggregated_before_reservation(self) -> None:
        result = self.reserve(
            "AGG-1",
            [
                self.item(servings=2),
                self.item(servings=1),
            ],
        )
        self.assertTrue(result.success, result.message)
        reservation = result.data["reservation"]
        self.assertEqual(1, len(reservation["items"]))
        self.assertEqual(3, reservation["items"][0]["servings"])
        self.assertEqual(90, reservation["items"][0]["base_amount"])
        self.assertEqual(90, self.inventory("COFFEE")["reserved_qty"])

    def test_release_reservation_is_idempotent_and_keeps_physical_stock(self) -> None:
        missing = self.service.release_reservation("NO-SUCH-ORDER")
        self.assertTrue(missing.success)
        self.assertEqual(Code.NO_ACTIVE_RESERVATION, missing.code)
        self.assertFalse(missing.stock_deducted)

        self.assertTrue(self.reserve().success)
        released = self.service.release_reservation("ORDER-1")
        self.assertTrue(released.success)
        self.assertEqual(Code.RELEASED, released.code)
        self.assertTrue(released.released)
        self.assertFalse(released.stock_deducted)
        coffee = self.inventory("COFFEE")
        self.assertEqual(100, coffee["stock_qty"])
        self.assertEqual(0, coffee["reserved_qty"])

        repeated = self.service.release_reservation("ORDER-1")
        self.assertTrue(repeated.success)
        self.assertEqual(Code.ALREADY_RELEASED, repeated.code)
        self.assertFalse(repeated.stock_deducted)

    def test_partial_consumption_deducts_actual_and_releases_remainder(self) -> None:
        self.assertTrue(self.reserve().success)
        result = self.service.settle_consumption(
            order_id="ORDER-1",
            actual_items=[
                {
                    "ingredient_id": "COFFEE",
                    "consumed_amount": 20,
                    "unit": "ml",
                }
            ],
        )
        self.assertTrue(result.success, result.message)
        self.assertEqual(Code.SETTLED, result.code)
        coffee = self.inventory("COFFEE")
        self.assertEqual(80, coffee["stock_qty"])
        self.assertEqual(0, coffee["reserved_qty"])
        self.assertEqual(80, coffee["available_qty"])

        repeated = self.service.settle_consumption(order_id="ORDER-1")
        self.assertTrue(repeated.success)
        self.assertEqual(Code.ALREADY_SETTLED, repeated.code)
        self.assertTrue(repeated.stock_deducted)
        self.assertEqual(80, self.inventory("COFFEE")["stock_qty"])

        release = self.service.release_reservation("ORDER-1")
        self.assertFalse(release.success)
        self.assertEqual(Code.STOCK_ALREADY_DEDUCTED, release.code)
        self.assertTrue(release.stock_deducted)

        ledger = self.service.get_ledger(order_id="ORDER-1")
        self.assertEqual(1, len(ledger.data["items"]))
        self.assertEqual(-20, ledger.data["items"][0]["delta_qty"])

    def test_zero_consumption_requires_release(self) -> None:
        self.assertTrue(self.reserve().success)
        result = self.service.settle_consumption(
            order_id="ORDER-1",
            actual_items=[
                {
                    "ingredient_id": "COFFEE",
                    "consumed_amount": 0,
                    "unit": "ml",
                }
            ],
        )
        self.assertFalse(result.success)
        self.assertEqual(Code.INVALID_CONSUMPTION, result.code)
        self.assertEqual(60, self.inventory("COFFEE")["reserved_qty"])

    def test_consumption_cannot_exceed_reservation(self) -> None:
        self.assertTrue(self.reserve().success)
        result = self.service.settle_consumption(
            order_id="ORDER-1",
            actual_items=[
                {
                    "ingredient_id": "COFFEE",
                    "consumed_amount": 61,
                    "unit": "ml",
                }
            ],
        )
        self.assertFalse(result.success)
        self.assertEqual(Code.CONSUMPTION_EXCEEDS_RESERVATION, result.code)
        self.assertEqual(100, self.inventory("COFFEE")["stock_qty"])
        self.assertEqual(60, self.inventory("COFFEE")["reserved_qty"])

    def test_restock_and_adjustment_are_idempotent(self) -> None:
        first = self.service.restock(
            request_id="RESTOCK-1",
            ingredient_id="COFFEE",
            qty=50,
            operator="maintainer-1",
        )
        self.assertTrue(first.success)
        self.assertEqual(150, first.data["after_qty"])

        repeated = self.service.restock(
            request_id="RESTOCK-1",
            ingredient_id="COFFEE",
            qty=50,
            operator="maintainer-1",
        )
        self.assertTrue(repeated.success)
        self.assertEqual(Code.ALREADY_APPLIED, repeated.code)
        self.assertEqual(150, self.inventory("COFFEE")["stock_qty"])

        adjusted = self.service.adjust_stock(
            request_id="ADJUST-1",
            ingredient_id="COFFEE",
            delta_qty=-10,
            operator="admin",
            reason="盘点误差",
        )
        self.assertTrue(adjusted.success)
        self.assertEqual(140, adjusted.data["after_qty"])

    def test_adjustment_cannot_drop_below_reserved(self) -> None:
        self.assertTrue(self.reserve().success)
        result = self.service.adjust_stock(
            request_id="ADJUST-LOW",
            ingredient_id="COFFEE",
            delta_qty=-50,
            operator="admin",
            reason="invalid adjustment",
        )
        self.assertFalse(result.success)
        self.assertEqual(Code.INSUFFICIENT_UNRESERVED_STOCK, result.code)
        self.assertEqual(100, self.inventory("COFFEE")["stock_qty"])

    def test_disabled_ingredient_is_rejected(self) -> None:
        result = self.reserve(
            "DISABLED-ORDER",
            [self.item("DISABLED", servings=1, amount_per_serving=1, unit="个")],
        )
        self.assertFalse(result.success)
        self.assertEqual(Code.INGREDIENT_DISABLED, result.code)

    def test_low_stock_query_uses_available_quantity(self) -> None:
        self.service.adjust_stock(
            request_id="SET-LOW",
            ingredient_id="COFFEE",
            delta_qty=-80,
            operator="admin",
            reason="test low stock",
        )
        low = self.service.list_inventory(low_stock_only=True)
        ids = {item["ingredient_id"] for item in low.data["items"]}
        self.assertIn("COFFEE", ids)

    def test_user_summary_is_derived_from_sale_facts(self) -> None:
        sales = [
            ("S1", "DRINK-A", 1000, "2026-12-01T09:00:00+00:00"),
            ("S2", "DRINK-A", 1000, "2026-12-01T10:00:00+00:00"),
            ("S3", "DRINK-B", 1200, "2026-12-01T19:00:00+08:00"),
        ]
        for order_id, drink_id, amount, sold_at in sales:
            result = self.service.record_completed_sale(
                order_id=order_id,
                user_id="USER-1",
                drink_id=drink_id,
                amount_cents=amount,
                sold_at=sold_at,
            )
            self.assertTrue(result.success, result.message)

        summary = self.service.get_user_summary(user_id="USER-1")
        self.assertTrue(summary.success)
        self.assertEqual(3, summary.data["buy_count"])
        self.assertEqual("DRINK-A", summary.data["favorite_drink"])
        self.assertEqual(3200, summary.data["total_amount_cents"])
        self.assertEqual(
            "2026-12-01T11:00:00+00:00",
            summary.data["last_buy_at"],
        )


if __name__ == "__main__":
    unittest.main()

