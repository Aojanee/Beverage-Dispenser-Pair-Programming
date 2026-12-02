"""机器维护模块的单元测试（仅标准库）。"""

import unittest
from datetime import datetime, timezone

from machine import models as m
from machine.service import MachineService


class FakeClock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def issued_at(clock: FakeClock, seconds_ago: float = 0.0) -> str:
    stamp = clock.now - seconds_ago
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def request(clock, order_id, items, seconds_ago=0.0, machine_id="M01"):
    return {
        "order_id": order_id,
        "machineId": machine_id,
        "issuedAt": issued_at(clock, seconds_ago),
        "maxDelaySeconds": 10,
        "items": items,
    }


class MachineServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.service = MachineService(clock=self.clock)
        self.service.register_machine("M01", "1F", [
            {"slot_id": "A1", "sku_id": "ING_COLA", "capacity": 10, "qty_ref": 5},
            {"slot_id": "A2", "sku_id": "ING_SODA", "capacity": 10, "qty_ref": 3},
            {"slot_id": "A3", "sku_id": "ING_TEA", "capacity": 10, "qty_ref": 1},
        ])

    def slot(self, slot_id="A1"):
        for item in self.service.availability("M01")["slots"]:
            if item["slot_id"] == slot_id:
                return item
        raise AssertionError("货道不存在")

    # ---------------------------------------------------------------- 出杯
    def test_success_consumes_one_serving(self):
        result = self.service.dispense(request(self.clock, "O1", [{"ingredient_id": "ING_COLA", "servings": 1}]))
        self.assertEqual(result.status, m.SUCCESS)
        self.assertEqual(result.consumed[0].slotId, "A1")
        self.assertEqual(result.consumed[0].skuId, "ING_COLA")
        self.assertEqual(result.consumed[0].servings, 1)
        self.assertEqual(self.slot("A1")["qty_ref"], 4)

    def test_duplicate_order_id_is_idempotent(self):
        payload = request(self.clock, "O1", [{"ingredient_id": "ING_COLA", "servings": 1}])
        first = self.service.dispense(payload)
        second = self.service.dispense(payload)
        self.assertEqual(first, second)
        self.assertEqual(self.slot("A1")["qty_ref"], 4)

    def test_partial_consumption_returns_consumed_items(self):
        self.service.plan_dispense("O2", "PARTIAL")
        result = self.service.dispense(request(self.clock, "O2", [
            {"ingredient_id": "ING_COLA", "servings": 1},
            {"ingredient_id": "ING_SODA", "servings": 1},
        ]))
        self.assertEqual(result.status, m.PARTIAL_CONSUMPTION)
        self.assertEqual(len(result.consumed), 1)
        self.assertEqual(self.slot("A1")["qty_ref"], 4)
        self.assertEqual(self.slot("A2")["qty_ref"], 3)

    def test_insufficient_stock_does_not_consume(self):
        result = self.service.dispense(request(self.clock, "O3", [{"ingredient_id": "ING_COLA", "servings": 99}]))
        self.assertEqual(result.status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(result.fail_reason, "INSUFFICIENT_STOCK")
        self.assertEqual(self.slot("A1")["qty_ref"], 5)

    def test_duplicate_items_cannot_exceed_stock(self):
        result = self.service.dispense(request(self.clock, "O4", [
            {"ingredient_id": "ING_TEA", "servings": 1},
            {"ingredient_id": "ING_TEA", "servings": 1},
        ]))
        self.assertEqual(result.status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(self.slot("A3")["qty_ref"], 1)

    def test_machine_unavailable_after_fault(self):
        self.service.plan_dispense("O5", "FAIL")
        result = self.service.dispense(request(self.clock, "O5", [{"ingredient_id": "ING_COLA", "servings": 1}]))
        self.assertEqual(result.status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(result.fail_reason, "DEVICE_ERROR")
        self.assertFalse(self.service.is_sellable("M01"))
        self.assertEqual(self.slot("A1")["sale_state"], m.PAUSED_FAULT)

        again = self.service.dispense(request(self.clock, "O6", [{"ingredient_id": "ING_COLA", "servings": 1}]))
        self.assertEqual(again.fail_reason, "MACHINE_NOT_AVAILABLE")

    # ---------------------------------------------------------------- 超时
    def test_late_request_is_rejected_without_consumption(self):
        result = self.service.dispense(request(
            self.clock, "O7", [{"ingredient_id": "ING_COLA", "servings": 1}], seconds_ago=11,
        ))
        self.assertEqual(result.status, m.DISPENSE_EXPIRED)
        self.assertEqual(self.slot("A1")["qty_ref"], 5)

    def test_expired_record_is_queryable(self):
        self.service.dispense(request(
            self.clock, "O8", [{"ingredient_id": "ING_COLA", "servings": 1}], seconds_ago=30,
        ))
        self.assertEqual(self.service.get_dispense_result("O8").status, m.DISPENSE_EXPIRED)

    def test_unknown_order_returns_not_found(self):
        self.assertEqual(self.service.get_dispense_result("NOPE").status, m.NOT_FOUND)

    # ---------------------------------------------------------------- 货道
    def test_paused_restock_slot_is_not_sellable(self):
        machine = self.service._machines["M01"]
        machine.slots["A1"].sale_state = m.PAUSED_RESTOCK
        result = self.service.dispense(request(self.clock, "O9", [{"ingredient_id": "ING_COLA", "servings": 1}]))
        self.assertEqual(result.fail_reason, "SLOT_UNAVAILABLE")
        self.assertEqual(self.slot("A1")["qty_ref"], 5)

    def test_sold_out_slot_restored_by_restock(self):
        self.service.dispense(request(self.clock, "O10", [{"ingredient_id": "ING_TEA", "servings": 1}]))
        self.assertEqual(self.slot("A3")["sale_state"], m.SOLD_OUT)
        self.service.restock("M01", [{"slot_id": "A3", "servings": 2}])
        self.assertEqual(self.slot("A3")["sale_state"], m.ON_SALE)
        self.assertEqual(self.slot("A3")["qty_ref"], 2)

    def test_restock_over_capacity_is_rejected(self):
        with self.assertRaises(ValueError):
            self.service.restock("M01", [{"slot_id": "A1", "servings": 6}])

    # ---------------------------------------------------------------- 工单
    def test_fault_creates_ticket_and_resolution_restores_sales(self):
        ticket = self.service.report_fault("M01", "JAM", "A2")
        self.assertEqual(ticket.status, m.TICKET_OPEN)
        self.assertFalse(self.service.is_sellable("M01"))
        self.service.resolve_ticket(ticket.ticket_id, resolution="清理出料口")
        self.assertTrue(self.service.is_sellable("M01"))
        self.assertEqual(self.slot("A2")["sale_state"], m.ON_SALE)

    # ---------------------------------------------------------------- 兼容性
    def test_consumed_item_matches_sales_port_shape(self):
        result = self.service.dispense(request(self.clock, "O11", [{"ingredient_id": "ING_COLA", "servings": 2}]))
        item = result.consumed[0]
        self.assertEqual((item.slotId, item.skuId, item.servings), ("A1", "ING_COLA", 2))
        self.assertIsInstance(result.status, str)

    def test_is_sellable_matches_sales_port(self):
        self.assertTrue(self.service.is_sellable("M01"))
        self.assertFalse(self.service.is_sellable("M-UNKNOWN"))


if __name__ == "__main__":
    unittest.main()