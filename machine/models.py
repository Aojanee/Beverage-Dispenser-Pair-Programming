"""机器维护模块的领域模型与状态常量。

字段命名尽量与销售端 ``sales.sales`` 中的接口对象保持一致，
以便本模块的服务对象可以直接作为 ``MachinePort`` 使用。
"""

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

# ---- 货道可售状态 ----
ON_SALE = "ON_SALE"
PAUSED_RESTOCK = "PAUSED_RESTOCK"
PAUSED_FAULT = "PAUSED_FAULT"
SOLD_OUT = "SOLD_OUT"
DISABLED = "DISABLED"

# ---- 机器状态 ----
ONLINE = "ONLINE"
LOW_STOCK = "LOW_STOCK"
RESTOCKING = "RESTOCKING"
FAULT = "FAULT"
MAINTENANCE = "MAINTENANCE"
OFFLINE = "OFFLINE"

# 这些状态下机器不再接单
BLOCKED_MACHINE_STATES = (FAULT, MAINTENANCE, OFFLINE)

# ---- 制饮结果 ----
SUCCESS = "SUCCESS"
FAILED_NO_CONSUMPTION = "FAILED_NO_CONSUMPTION"
PARTIAL_CONSUMPTION = "PARTIAL_CONSUMPTION"
PROCESSING = "PROCESSING"
NOT_FOUND = "NOT_FOUND"
DISPENSE_EXPIRED = "DISPENSE_EXPIRED"

# ---- 工单状态 ----
TICKET_OPEN = "OPEN"
TICKET_ASSIGNED = "ASSIGNED"
TICKET_IN_PROGRESS = "IN_PROGRESS"
TICKET_RESOLVED = "RESOLVED"


@dataclass
class Slot:
    """货道。qty_ref 是传感器/人工录入的参考值，不是库存账本。"""

    slot_id: str
    sku_id: str
    capacity: int
    qty_ref: int = 0
    sale_state: str = ON_SALE
    amount_per_serving: Optional[int] = None
    unit: Optional[str] = None

    def can_sell(self, servings: int) -> bool:
        return self.sale_state == ON_SALE and self.qty_ref >= servings

    def to_dict(self) -> dict:
        return {
            "slot_id": self.slot_id,
            "sku_id": self.sku_id,
            "capacity": self.capacity,
            "qty_ref": self.qty_ref,
            "sale_state": self.sale_state,
            "sellable": self.qty_ref > 0 and self.sale_state == ON_SALE,
            "amount_per_serving": self.amount_per_serving,
            "unit": self.unit,
        }


@dataclass
class Machine:
    machine_id: str
    location: str
    model: str = "BVM-1"
    status: str = ONLINE
    slots: Dict[str, Slot] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "machine_id": self.machine_id,
            "location": self.location,
            "model": self.model,
            "status": self.status,
            "slots": [slot.to_dict() for slot in self.slots.values()],
        }


@dataclass(frozen=True)
class ConsumedItem:
    """实际消耗的货道食材。

    字段名与 ``sales.sales.ConsumedItem(slotId, skuId, servings)`` 一致，
    这样销售端不用做额外转换。
    """

    slotId: str
    skuId: str
    servings: int

    def to_dict(self) -> dict:
        return {"slotId": self.slotId, "skuId": self.skuId, "servings": self.servings}


@dataclass(frozen=True)
class DispenseResult:
    status: str
    consumed: Tuple[ConsumedItem, ...] = ()
    fail_reason: Optional[str] = None
    order_id: Optional[str] = None


@dataclass
class DispenseRecord:
    """一次制饮请求的持久化记录，order_id 是幂等键。"""

    order_id: str
    machine_id: str
    status: str
    consumed: Tuple[ConsumedItem, ...]
    fail_reason: Optional[str]
    started_at: float
    finished_at: Optional[float] = None

    def to_result(self) -> "DispenseResult":
        return DispenseResult(self.status, self.consumed, self.fail_reason, self.order_id)

    def to_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "status": self.status,
            "consumed": [item.to_dict() for item in self.consumed],
            "fail_reason": self.fail_reason,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass
class MaintenanceTicket:
    ticket_id: str
    machine_id: str
    fault_code: str
    slot_id: Optional[str]
    status: str
    created_at: float
    resolved_at: Optional[float] = None
    resolution: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "machine_id": self.machine_id,
            "fault_code": self.fault_code,
            "slot_id": self.slot_id,
            "status": self.status,
            "created_at": self.created_at,
            "resolved_at": self.resolved_at,
            "resolution": self.resolution,
        }


@dataclass(frozen=True)
class Alert:
    alert_id: str
    machine_id: str
    slot_id: Optional[str]
    level: str
    message: str
    created_at: float

    def to_dict(self) -> dict:
        return {
            "alert_id": self.alert_id,
            "machine_id": self.machine_id,
            "slot_id": self.slot_id,
            "level": self.level,
            "message": self.message,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class OperationLog:
    log_id: str
    operator_id: str
    action: str
    target_type: str
    target_id: str
    detail: dict
    at: float

    def to_dict(self) -> dict:
        return {
            "log_id": self.log_id,
            "operator_id": self.operator_id,
            "action": self.action,
            "target_type": self.target_type,
            "target_id": self.target_id,
            "detail": self.detail,
            "at": self.at,
        }
