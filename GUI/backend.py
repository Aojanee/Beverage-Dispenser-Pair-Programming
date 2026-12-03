"""GUI 与自动饮料机后端之间的适配层。

默认使用 DemoBackend，保证 GUI 可独立运行；接入团队后端时使用 SalesServiceBackend。
不在 GUI 层自行扣库存、收款或执行制饮。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence
from uuid import uuid4


@dataclass(frozen=True)
class IngredientView:
    ingredient_id: str
    name: str
    unit_price: int  # 人民币分/份
    unit: str = "份"
    available_quantity: int | None = None
    enabled: bool = True


@dataclass(frozen=True)
class OrderView:
    order_id: str
    machine_id: str
    payable_amount: int
    order_status: str
    payment_status: str
    production_status: str
    inventory_status: str = "unknown"
    error_code: str | None = None
    shortages: tuple[Any, ...] = ()


class Backend(Protocol):
    def list_ingredients(self) -> Sequence[IngredientView]: ...
    def machine_sellable(self, machine_id: str) -> bool: ...
    def create_order(self, machine_id: str, items: dict[str, int]) -> OrderView: ...
    def pay(self, order_id: str) -> OrderView: ...
    def cancel_order(self, order_id: str) -> OrderView: ...
    def get_order_status(self, order_id: str) -> OrderView: ...


class DemoBackend:
    """独立演示后端。所有业务状态仅保存在内存中，不代表真实库存或真实支付。"""
    def __init__(self) -> None:
        self._ingredients = [
            IngredientView("ING_MILK", "牛奶", 300, "份", 30),
            IngredientView("ING_TEA", "茶底", 200, "份", 40),
            IngredientView("ING_PEARL", "珍珠", 150, "份", 20),
            IngredientView("ING_SYRUP", "糖浆", 80, "份", 25),
            IngredientView("ING_COFFEE", "咖啡液", 350, "份", 18),
        ]
        self._orders: dict[str, OrderView] = {}
        self._next_production_result = "success"

    def list_ingredients(self) -> Sequence[IngredientView]:
        return tuple(self._ingredients)

    def machine_sellable(self, machine_id: str) -> bool:
        return bool(machine_id.strip())

    def set_next_production_result(self, result: str) -> None:
        if result not in {"success", "fail"}:
            raise ValueError("result must be success or fail")
        self._next_production_result = result

    def create_order(self, machine_id: str, items: dict[str, int]) -> OrderView:
        if not self.machine_sellable(machine_id):
            raise ValueError("机器编号不能为空或设备不可售")
        if not items:
            raise ValueError("请至少选择一种食材")
        catalog = {item.ingredient_id: item for item in self._ingredients}
        total = 0
        for ingredient_id, quantity in items.items():
            item = catalog.get(ingredient_id)
            if item is None or not item.enabled:
                raise ValueError(f"食材不可用：{ingredient_id}")
            if type(quantity) is not int or quantity <= 0:
                raise ValueError("食材份数必须为正整数")
            if item.available_quantity is not None and quantity > item.available_quantity:
                raise ValueError(f"{item.name}库存不足，可用 {item.available_quantity} 份")
            total += item.unit_price * quantity
        order_id = uuid4().hex
        order = OrderView(order_id, machine_id, total, "pending_payment", "unpaid", "not_started", "not_reserved")
        self._orders[order_id] = order
        return order

    def pay(self, order_id: str) -> OrderView:
        order = self._get(order_id)
        if order.order_status != "pending_payment":
            return order
        if self._next_production_result == "fail":
            updated = OrderView(order.order_id, order.machine_id, order.payable_amount,
                                "refund_pending", "refund_pending", "failed_no_consumption",
                                "released", "DEMO_DISPENSE_FAILED")
        else:
            updated = OrderView(order.order_id, order.machine_id, order.payable_amount,
                                "completed", "paid", "success", "settled")
        self._orders[order_id] = updated
        self._next_production_result = "success"
        return updated

    def cancel_order(self, order_id: str) -> OrderView:
        order = self._get(order_id)
        if order.order_status == "pending_payment":
            order = OrderView(order.order_id, order.machine_id, order.payable_amount,
                              "cancelled", "unpaid", "not_started", "released")
            self._orders[order_id] = order
        return order

    def get_order_status(self, order_id: str) -> OrderView:
        return self._get(order_id)

    def _get(self, order_id: str) -> OrderView:
        try:
            return self._orders[order_id]
        except KeyError as exc:
            raise LookupError("当前运行中的后端找不到该订单；请勿直接重复下单") from exc


class SalesServiceBackend:
    """对接仓库 sales.sales.SalesService 的薄适配器。

    sales_service 必须由团队集成入口使用真实 IngredientPort、InventoryPort、MachinePort 创建。
    ingredient_provider 可选；不传时从 SalesService 的 IngredientPort 读取食材目录。
    """
    def __init__(self, sales_service: Any, ingredient_provider: Any,
                 machine_status_provider: Any) -> None:
        if ingredient_provider is None or machine_status_provider is None:
            raise ValueError("接入真实销售端时，必须传入食材目录服务和机器状态服务")
        self.sales_service = sales_service
        self.ingredient_provider = ingredient_provider
        self.machine_status_provider = machine_status_provider

    def list_ingredients(self) -> Sequence[IngredientView]:
        provider = self.ingredient_provider
        raw_items = provider.get_ingredients()
        result = []
        for item in raw_items:
            result.append(IngredientView(
                ingredient_id=item.ingredient_id,
                name=item.name,
                unit_price=item.unit_price,
                unit=item.unit,
                available_quantity=None,
                enabled=item.enabled,
            ))
        return tuple(result)

    def machine_sellable(self, machine_id: str) -> bool:
        return bool(self.machine_status_provider.is_sellable(machine_id))

    def create_order(self, machine_id: str, items: dict[str, int]) -> OrderView:
        from sales.sales import RecipeItem
        order = self.sales_service.create_order(
            machine_id,
            [RecipeItem(ingredient_id, quantity) for ingredient_id, quantity in items.items()],
        )
        return self._convert(order)

    def pay(self, order_id: str) -> OrderView:
        return self._convert(self.sales_service.pay(order_id))

    def cancel_order(self, order_id: str) -> OrderView:
        return self._convert(self.sales_service.cancel_order(order_id))

    def get_order_status(self, order_id: str) -> OrderView:
        return self._convert(self.sales_service.get_order_status(order_id))

    @staticmethod
    def _convert(value: Any) -> OrderView:
        return OrderView(
            order_id=value.order_id,
            machine_id=value.machineId,
            payable_amount=value.payable_amount,
            order_status=value.order_status,
            payment_status=value.payment_status,
            production_status=value.production_status,
            inventory_status=value.inventory_status,
            error_code=value.error_code,
            shortages=tuple(value.shortages),
        )
