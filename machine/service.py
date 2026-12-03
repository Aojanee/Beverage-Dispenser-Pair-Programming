"""机器维护服务：货道台账、补货、故障工单与制饮。

服务对象同时实现了销售端 ``MachinePort`` 需要的三个方法
(``is_sellable`` / ``dispense`` / ``get_dispense_result``)，可在单进程内直接传入
``SalesService``；也可通过 ``http_api`` 以 REST 方式对外提供。

本模块是 Demo 实现：出杯动作是模拟的，状态保存在内存里，进程重启后清空。
"""

from datetime import datetime, timezone
from copy import deepcopy
from threading import RLock
from time import time as _time
from typing import Callable, Dict, List, Mapping, Optional, Tuple
from uuid import uuid4

from . import models as m


class DispenseFailure(Exception):
    """内部使用：出杯前校验未通过，携带失败原因。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: object) -> Optional[float]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _pick(mapping: Mapping, *keys: str):
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _positive_int(value: object, default: int) -> int:
    if type(value) is int and value > 0:
        return value
    return default


class MachineService:
    """内存版机器维护服务。所有写操作串行执行。"""

    def __init__(self, clock: Callable[[], float] = _time) -> None:
        self._clock = clock
        self._machines: Dict[str, m.Machine] = {}
        self._dispenses: Dict[str, m.DispenseRecord] = {}
        self._tickets: Dict[str, m.MaintenanceTicket] = {}
        self._alerts: List[m.Alert] = []
        self._logs: List[m.OperationLog] = []
        self._planned: Dict[str, str] = {}
        self._restocks: dict = {}
        self._pre_fault_states: dict = {}
        self._lock = RLock()

    # ------------------------------------------------------------------ 台账
    def register_machine(
        self,
        machine_id: str,
        location: str,
        slots: List[Mapping],
        model: str = "BVM-1",
    ) -> m.Machine:
        """注册机器与货道。slots 每项需要 slot_id、sku_id、capacity，可选 qty_ref。"""
        with self._lock:
            if not machine_id or machine_id in self._machines:
                raise ValueError("机器编号为空或已存在")
            machine = m.Machine(machine_id, location, model)
            for raw in slots:
                slot_id = raw.get("slot_id")
                sku_id = raw.get("sku_id")
                capacity = _positive_int(raw.get("capacity"), 0)
                qty_ref = raw.get("qty_ref", 0)
                if not slot_id or not sku_id or capacity <= 0:
                    raise ValueError("货道需要 slot_id、sku_id 和正整数 capacity")
                if slot_id in machine.slots:
                    raise ValueError("货道编号不能重复")
                if type(qty_ref) is not int or qty_ref < 0 or qty_ref > capacity:
                    raise ValueError("qty_ref 必须是 0 到 capacity 之间的整数")
                amount = raw.get("amount_per_serving")
                unit = raw.get("unit")
                if (amount is not None or unit is not None) and (
                    type(amount) is not int or amount <= 0
                    or not isinstance(unit, str) or not unit.strip()
                ):
                    raise ValueError("货道计量配置需要正整数每份用量及单位")
                machine.slots[slot_id] = m.Slot(
                    slot_id, sku_id, capacity, qty_ref,
                    m.SOLD_OUT if qty_ref == 0 else m.ON_SALE,
                    amount_per_serving=amount, unit=unit,
                )
            self._machines[machine_id] = machine
            self._log("SYSTEM", "REGISTER_MACHINE", "machine", machine_id,
                      {"slots": len(machine.slots)})
            return machine

    def list_machines(self) -> List[dict]:
        with self._lock:
            return [machine.to_dict() for machine in self._machines.values()]

    def availability(self, machine_id: str) -> dict:
        with self._lock:
            machine = self._require(machine_id)
            return {
                "machine_id": machine.machine_id,
                "status": machine.status,
                "sellable": self._machine_sellable(machine),
                "slots": [slot.to_dict() for slot in machine.slots.values()],
            }

    def is_sellable(self, machine_id: str) -> bool:
        """销售端 MachinePort.is_sellable 的实现。"""
        with self._lock:
            machine = self._machines.get(machine_id)
            return bool(machine and self._machine_sellable(machine))

    # ------------------------------------------------------------------ 补货
    def restock(self, machine_id: str, items: List[Mapping], operator: str = "demo",
                *, request_id: Optional[str] = None) -> List[dict]:
        """补货：按货道增加 qty_ref，售罄货道恢复可售。items: [{slot_id, servings}]。"""
        with self._lock:
            machine = self._require(machine_id)
            if not isinstance(items, list) or not items:
                raise ValueError("补货清单不能为空，且必须为列表")
            totals = {}
            for raw in items:
                if not isinstance(raw, Mapping):
                    raise ValueError("补货项必须为对象")
                slot_id = raw.get("slot_id")
                servings = raw.get("servings")
                if not isinstance(slot_id, str) or not slot_id.strip() or type(servings) is not int or servings <= 0:
                    raise ValueError("补货项需要 slot_id 和正整数 servings")
                totals[slot_id] = totals.get(slot_id, 0) + servings
            signature = (machine_id, operator, tuple(sorted(totals.items())))
            if request_id is not None:
                if not isinstance(request_id, str) or not request_id.strip():
                    raise ValueError("补货请求编号必须为非空字符串")
                existing = self._restocks.get(request_id)
                if existing is not None:
                    if existing[0] != signature:
                        raise ValueError("同一补货请求编号对应不同内容")
                    return deepcopy(existing[1])
            plan = []
            for slot_id, servings in totals.items():
                slot = machine.slots.get(slot_id)
                if slot is None:
                    raise ValueError("货道不存在: %s" % slot_id)
                if slot.qty_ref + servings > slot.capacity:
                    raise ValueError("补货后超过货道容量: %s" % slot_id)
                plan.append((slot, servings))
            changed = []
            for slot, servings in plan:
                slot.qty_ref += servings
                if slot.sale_state == m.SOLD_OUT:
                    slot.sale_state = m.ON_SALE
                changed.append(slot.to_dict())
                self._log(operator, "RESTOCK", "slot", slot.slot_id,
                          {"servings": servings, "qty_ref": slot.qty_ref})
            if machine.status == m.LOW_STOCK and all(
                slot.qty_ref >= slot.capacity // 4 for slot in machine.slots.values()
            ):
                machine.status = m.ONLINE
            if request_id is not None:
                self._restocks[request_id] = (signature, deepcopy(changed))
            return changed

    # ------------------------------------------------------------------ 故障
    def report_fault(
        self,
        machine_id: str,
        fault_code: str,
        slot_id: Optional[str] = None,
        operator: str = "demo",
    ) -> m.MaintenanceTicket:
        """上报故障：机器转 FAULT，相关货道停售，生成工单与告警。"""
        with self._lock:
            machine = self._require(machine_id)
            return self._raise_fault(machine, fault_code, slot_id, operator)

    def resolve_ticket(self, ticket_id: str, resolution: str = "fixed", operator: str = "demo") -> dict:
        with self._lock:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise LookupError("工单不存在: %s" % ticket_id)
            if ticket.status == m.TICKET_RESOLVED:
                return ticket.to_dict()
            ticket.status = m.TICKET_RESOLVED
            ticket.resolved_at = self._clock()
            ticket.resolution = resolution
            machine = self._machines[ticket.machine_id]
            still_open = [
                item for item in self._tickets.values()
                if item.machine_id == machine.machine_id and item.status != m.TICKET_RESOLVED
            ]
            if not still_open:
                machine.status = m.ONLINE
            for slot in machine.slots.values():
                affected = any(item.slot_id is None or item.slot_id == slot.slot_id for item in still_open)
                if slot.sale_state == m.PAUSED_FAULT and not affected:
                    previous = self._pre_fault_states.pop((machine.machine_id, slot.slot_id), m.ON_SALE)
                    slot.sale_state = (previous if previous in (m.DISABLED, m.PAUSED_RESTOCK)
                                       else m.ON_SALE if slot.qty_ref > 0 else m.SOLD_OUT)
            self._log(operator, "RESOLVE_TICKET", "ticket", ticket_id, {"resolution": resolution})
            return ticket.to_dict()

    def list_tickets(self) -> List[dict]:
        with self._lock:
            return [ticket.to_dict() for ticket in self._tickets.values()]

    def list_alerts(self) -> List[dict]:
        with self._lock:
            return [alert.to_dict() for alert in self._alerts]

    # ------------------------------------------------------------------ 制饮
    def plan_dispense(self, order_id: str, mode: str) -> None:
        """仅用于演示与测试：预设订单的出杯结果。

        mode: SUCCESS（默认）/ FAIL（设备故障、未消耗）/ PARTIAL（只消耗第一项）。
        """
        if mode not in ("SUCCESS", "FAIL", "PARTIAL"):
            raise ValueError("mode 只能是 SUCCESS、FAIL 或 PARTIAL")
        with self._lock:
            self._planned[order_id] = mode

    def dispense(self, request: Mapping) -> m.DispenseResult:
        """销售端 MachinePort.dispense 的实现，同步返回结果。"""
        if not isinstance(request, Mapping):
            raise ValueError("请求必须为对象")
        order_id = _pick(request, "order_id", "orderId")
        machine_id = _pick(request, "machineId", "machine_id")
        if not all(isinstance(value, str) and value.strip() for value in (order_id, machine_id)):
            raise ValueError("请求缺少 order_id 或 machineId")
        with self._lock:
            existing = self._dispenses.get(order_id)
            if existing is not None:
                return existing.to_result()

            now = self._clock()
            issued_at = _parse_iso(_pick(request, "issuedAt", "issued_at"))
            if issued_at is None:
                return self._reject(order_id, machine_id, "INVALID_TIMESTAMP", now).to_result()
            max_delay = _positive_int(_pick(request, "maxDelaySeconds", "max_delay_seconds"), 10)
            if issued_at is not None and now - issued_at > max_delay:
                record = self._record(order_id, machine_id, m.DISPENSE_EXPIRED, (), "REQUEST_EXPIRED", now)
                self._log("SYSTEM", "DISPENSE_EXPIRED", "order", order_id,
                          {"delay_seconds": round(now - issued_at, 3)})
                return record.to_result()

            machine = self._machines.get(machine_id)
            if machine is None:
                return self._reject(order_id, machine_id, "MACHINE_NOT_FOUND", now).to_result()
            if machine.status in m.BLOCKED_MACHINE_STATES:
                return self._reject(order_id, machine_id, "MACHINE_NOT_AVAILABLE", now, machine).to_result()

            items = request.get("items") or []
            try:
                plan = self._plan_items(machine, items)
            except DispenseFailure as exc:
                return self._reject(order_id, machine_id, exc.reason, now, machine).to_result()

            mode = self._planned.pop(order_id, "SUCCESS")
            if mode == "FAIL":
                self._raise_fault(machine, "DISPENSE_DEVICE_ERROR", plan[0][0].slot_id, "SYSTEM")
                return self._reject(order_id, machine_id, "DEVICE_ERROR", now, machine).to_result()
            if mode == "PARTIAL":
                consumed = self._consume(plan[:1])
                self._raise_fault(machine, "DISPENSE_JAM", plan[0][0].slot_id, "SYSTEM")
                record = self._record(order_id, machine_id, m.PARTIAL_CONSUMPTION,
                                      consumed, "JAM", now, machine)
                self._log("SYSTEM", "DISPENSE_PARTIAL", "order", order_id,
                          {"consumed": [item.to_dict() for item in consumed]})
                return record.to_result()

            consumed = self._consume(plan)
            record = self._record(order_id, machine_id, m.SUCCESS, consumed, None, now, machine)
            self._log("SYSTEM", "DISPENSE_SUCCESS", "order", order_id,
                      {"consumed": [item.to_dict() for item in consumed]})
            return record.to_result()

    def get_dispense_result(self, order_id: str) -> m.DispenseResult:
        """销售端 MachinePort.get_dispense_result 的实现。"""
        with self._lock:
            record = self._dispenses.get(order_id)
            if record is None:
                return m.DispenseResult(m.NOT_FOUND, (), None, order_id)
            return record.to_result()

    def reject_dispense(self, order_id: str, machine_id: str, reason: str) -> m.DispenseResult:
        """Record a facade rejection without actuating; keep it idempotent."""
        if not all(isinstance(value, str) and value.strip() for value in (order_id, machine_id, reason)):
            raise ValueError("拒绝结果需要非空订单号、机器号和原因")
        with self._lock:
            existing = self._dispenses.get(order_id)
            if existing is not None:
                return existing.to_result()
            return self._reject(order_id, machine_id, reason, self._clock(),
                                self._machines.get(machine_id)).to_result()

    def list_logs(self) -> List[dict]:
        with self._lock:
            return [log.to_dict() for log in self._logs]

    # ------------------------------------------------------------------ 内部
    def _require(self, machine_id: str) -> m.Machine:
        machine = self._machines.get(machine_id)
        if machine is None:
            raise LookupError("机器不存在: %s" % machine_id)
        return machine

    @staticmethod
    def _machine_sellable(machine: m.Machine) -> bool:
        if machine.status in m.BLOCKED_MACHINE_STATES:
            return False
        return any(slot.can_sell(1) for slot in machine.slots.values())

    def _plan_items(self, machine: m.Machine, items: List[Mapping]) -> List[Tuple[m.Slot, int]]:
        if not isinstance(items, list) or not items:
            raise DispenseFailure("EMPTY_ITEMS")
        plan: List[Tuple[m.Slot, int]] = []
        for raw in items:
            if not isinstance(raw, Mapping):
                raise DispenseFailure("INVALID_ITEMS")
            sku_id = _pick(raw, "ingredient_id", "skuId", "sku_id")
            servings = _pick(raw, "servings", "quantity", "qty")
            if not sku_id or type(servings) is not int or servings <= 0:
                raise DispenseFailure("INVALID_ITEMS")
            candidates = [
                slot for slot in machine.slots.values()
                if slot.sku_id == sku_id and slot.can_sell(servings)
            ]
            if not candidates:
                same_sku = [slot for slot in machine.slots.values() if slot.sku_id == sku_id]
                if not same_sku:
                    raise DispenseFailure("SLOT_NOT_FOUND")
                if any(slot.sale_state != m.ON_SALE for slot in same_sku):
                    raise DispenseFailure("SLOT_UNAVAILABLE")
                raise DispenseFailure("INSUFFICIENT_STOCK")
            plan.append((max(candidates, key=lambda slot: slot.qty_ref), servings))

        totals: Dict[str, int] = {}
        for slot, servings in plan:
            totals[slot.slot_id] = totals.get(slot.slot_id, 0) + servings
        if any(slot.qty_ref < totals[slot.slot_id] for slot, _ in plan):
            raise DispenseFailure("INSUFFICIENT_STOCK")
        return plan

    @staticmethod
    def _consume(plan: List[Tuple[m.Slot, int]]) -> Tuple[m.ConsumedItem, ...]:
        consumed = []
        for slot, servings in plan:
            slot.qty_ref -= servings
            if slot.qty_ref <= 0:
                slot.qty_ref = 0
                slot.sale_state = m.SOLD_OUT
            consumed.append(m.ConsumedItem(slot.slot_id, slot.sku_id, servings))
        return tuple(consumed)

    def _record(
        self,
        order_id: str,
        machine_id: str,
        status: str,
        consumed: Tuple[m.ConsumedItem, ...],
        reason: Optional[str],
        now: float,
        machine: Optional[m.Machine] = None,
    ) -> m.DispenseRecord:
        record = m.DispenseRecord(order_id, machine_id, status, consumed, reason, now, now)
        self._dispenses[order_id] = record
        if machine is not None:
            self._refresh_status(machine)
        return record

    def _reject(
        self,
        order_id: str,
        machine_id: str,
        reason: str,
        now: float,
        machine: Optional[m.Machine] = None,
    ) -> m.DispenseRecord:
        return self._record(order_id, machine_id, m.FAILED_NO_CONSUMPTION, (), reason, now, machine)

    def _refresh_status(self, machine: m.Machine) -> None:
        if machine.status in m.BLOCKED_MACHINE_STATES:
            return
        low = [slot for slot in machine.slots.values() if slot.qty_ref <= slot.capacity // 10]
        machine.status = m.LOW_STOCK if low else m.ONLINE

    def _raise_fault(
        self,
        machine: m.Machine,
        fault_code: str,
        slot_id: Optional[str],
        operator: str,
    ) -> m.MaintenanceTicket:
        machine.status = m.FAULT
        if slot_id and slot_id in machine.slots:
            self._pre_fault_states.setdefault((machine.machine_id, slot_id), machine.slots[slot_id].sale_state)
            machine.slots[slot_id].sale_state = m.PAUSED_FAULT
        ticket = m.MaintenanceTicket(
            uuid4().hex[:12], machine.machine_id, fault_code, slot_id,
            m.TICKET_OPEN, self._clock(),
        )
        self._tickets[ticket.ticket_id] = ticket
        self._alerts.append(m.Alert(
            uuid4().hex[:12], machine.machine_id, slot_id, "CRITICAL",
            "设备故障: %s" % fault_code, self._clock(),
        ))
        self._log(operator, "REPORT_FAULT", "machine", machine.machine_id,
                  {"fault_code": fault_code, "slot_id": slot_id, "ticket_id": ticket.ticket_id})
        return ticket

    def _log(self, operator: str, action: str, target_type: str, target_id: str, detail: dict) -> None:
        self._logs.append(m.OperationLog(
            uuid4().hex[:12], operator, action, target_type, target_id, detail, self._clock(),
        ))
