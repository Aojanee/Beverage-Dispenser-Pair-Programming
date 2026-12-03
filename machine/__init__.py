"""机器维护模块。"""

from .models import (  # noqa: F401
    Alert,
    ConsumedItem,
    DispenseRecord,
    DispenseResult,
    Machine,
    MaintenanceTicket,
    OperationLog,
    Slot,
)
from .service import MachineService  # noqa: F401

__all__ = [
    "Alert",
    "ConsumedItem",
    "DispenseRecord",
    "DispenseResult",
    "Machine",
    "MaintenanceTicket",
    "MachineService",
    "OperationLog",
    "Slot",
]