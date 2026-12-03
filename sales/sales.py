"""自动饮料机销售端及跨模块接口。仅依赖 Python 标准库。"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from threading import Lock
from time import time
from typing import Callable, Literal, Optional, Protocol, Sequence, Union
from uuid import uuid4


Amount = Union[Decimal, int]


@dataclass(frozen=True)
class RecipeItem:
    ingredient_id: str
    quantity: int


@dataclass(frozen=True)
class Ingredient:
    ingredient_id: str
    name: str
    unit_price: int
    amount_per_serving: Amount
    unit: str
    enabled: bool
    ingredient_version: int


@dataclass(frozen=True)
class ValidatedItem(RecipeItem):
    amount_per_serving: Amount
    unit: str
    ingredient_version: int


@dataclass(frozen=True)
class RecipeError:
    code: str
    message: str
    ingredient_id: Optional[str] = None


@dataclass(frozen=True)
class RecipeValidation:
    valid: bool
    items: tuple[ValidatedItem, ...] = ()
    errors: tuple[RecipeError, ...] = ()
    drink_id: Optional[str] = None
    recipe_version: Optional[int] = None


@dataclass(frozen=True)
class ReservationItem:
    ingredient_id: str
    servings: int
    amount_per_serving: Amount
    unit: str
    ingredient_version: int


@dataclass(frozen=True)
class Shortage:
    ingredient_id: str
    name: str
    amount: Amount
    unit: str


@dataclass(frozen=True)
class InventoryResult:
    code: str
    stock_deducted: Optional[bool] = None
    shortages: tuple[Shortage, ...] = ()


@dataclass(frozen=True)
class ConsumedItem:
    slotId: str
    skuId: str
    servings: int


@dataclass(frozen=True)
class DispenseResult:
    status: Literal[
        "SUCCESS", "FAILED_NO_CONSUMPTION", "PARTIAL_CONSUMPTION",
        "PROCESSING", "NOT_FOUND", "DISPENSE_EXPIRED",
    ]
    consumed: tuple[ConsumedItem, ...] = ()


class IngredientPort(Protocol):
    def get_ingredients(self) -> Sequence[Ingredient]: ...

    def validate_recipe(self, items: tuple[RecipeItem, ...]) -> RecipeValidation: ...


class InventoryPort(Protocol):
    def check_stock(self, items: tuple[ReservationItem, ...]) -> InventoryResult: ...

    def reserve(self, order_id: str, items: tuple[ReservationItem, ...]) -> InventoryResult: ...

    def settle(self, order_id: str) -> InventoryResult: ...

    def release_reservation(self, order_id: str) -> InventoryResult: ...


class MachinePort(Protocol):
    def is_sellable(self, machine_id: str) -> bool: ...

    def dispense(self, request: dict) -> DispenseResult: ...

    def get_dispense_result(self, order_id: str) -> DispenseResult: ...


PaymentResult = Literal["SUCCESS", "FAILED", "PENDING"]


class PaymentPort(Protocol):
    def charge(self, order_id: str, amount: int) -> PaymentResult: ...

    def get_charge(self, order_id: str) -> PaymentResult: ...

    def refund(self, order_id: str, amount: int) -> PaymentResult: ...

    def get_refund(self, order_id: str) -> PaymentResult: ...


class DemoPayment:
    """记录模拟支付和全额退款，可按订单号查询。"""

    def __init__(self) -> None:
        self._charged: dict[str, int] = {}
        self._refunded: set[str] = set()
        self._lock = Lock()

    def charge(self, order_id: str, amount: int) -> PaymentResult:
        with self._lock:
            return "SUCCESS" if self._charged.setdefault(order_id, amount) == amount else "FAILED"

    def get_charge(self, order_id: str) -> PaymentResult:
        with self._lock:
            return "SUCCESS" if order_id in self._charged else "PENDING"

    def refund(self, order_id: str, amount: int) -> PaymentResult:
        with self._lock:
            if self._charged.get(order_id) != amount:
                return "FAILED"
            self._refunded.add(order_id)
            return "SUCCESS"

    def get_refund(self, order_id: str) -> PaymentResult:
        with self._lock:
            return "SUCCESS" if order_id in self._refunded else "PENDING"


class SalesError(Exception):
    def __init__(self, code: str, message: str, errors: tuple[RecipeError, ...] = (), *,
                 shortages: tuple[Shortage, ...] = (), recommendations: tuple[dict, ...] = (),
                 recommendation_error: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code
        self.errors = errors
        self.shortages = shortages
        self.recommendations = recommendations
        self.recommendation_error = recommendation_error


@dataclass(frozen=True)
class OrderStatus:
    order_id: str
    machineId: str
    payable_amount: int
    order_status: str
    payment_status: str
    production_status: str
    inventory_status: str
    error_code: Optional[str]
    shortages: tuple[Shortage, ...]
    consumed: tuple[ConsumedItem, ...]


@dataclass(frozen=True)
class OrderSnapshot:
    order_id: str
    machineId: str
    payable_amount: int
    items: tuple[ReservationItem, ...]
    unit_prices: tuple[tuple[str, int], ...]
    user_id: Optional[str]
    drink_id: Optional[str]
    recipe_version: Optional[int]


@dataclass
class _Order:
    snapshot: OrderSnapshot
    order_status: str = "pending_payment"
    payment_status: str = "unpaid"
    production_status: str = "not_started"
    inventory_status: str = "not_reserved"
    error_code: Optional[str] = None
    shortages: tuple[Shortage, ...] = ()
    consumed: tuple[ConsumedItem, ...] = ()
    not_found_deadline: float = 0.0
    next_poll: float = 0.0
    saw_processing: bool = False
    refund_started: bool = False
    lock: Lock = field(default_factory=Lock, repr=False)

    def view(self) -> OrderStatus:
        return OrderStatus(
            self.snapshot.order_id, self.snapshot.machineId, self.snapshot.payable_amount,
            self.order_status, self.payment_status, self.production_status,
            self.inventory_status, self.error_code, self.shortages, self.consumed,
        )


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


class SalesService:
    def __init__(
        self,
        ingredients: IngredientPort,
        inventory: InventoryPort,
        machine: MachinePort,
        payment: Optional[PaymentPort] = None,
        *,
        max_delay_seconds: int = 10,
        grace_seconds: int = 2,
        machine_quantity_field: Literal["servings", "quantity"] = "servings",
        clock: Callable[[], float] = time,
        order_registered: Optional[Callable[[OrderSnapshot], None]] = None,
        sale_completed: Optional[Callable[[OrderSnapshot], None]] = None,
    ) -> None:
        if not _positive_int(max_delay_seconds) or type(grace_seconds) is not int or grace_seconds < 0:
            raise ValueError("制作请求时限必须为正整数秒，缓冲时间必须为非负整数秒")
        if machine_quantity_field not in ("servings", "quantity"):
            raise ValueError("机器端份数字段必须为 servings 或 quantity")
        self._ingredients = ingredients
        self._inventory = inventory
        self._machine = machine
        self._payment = payment if payment is not None else DemoPayment()
        self._max_delay_seconds = max_delay_seconds
        self._grace_seconds = grace_seconds
        self._machine_quantity_field = machine_quantity_field
        self._clock = clock
        self._order_registered = order_registered
        self._sale_completed = sale_completed
        self._orders: dict[str, _Order] = {}
        self._lock = Lock()

    def create_order(
        self, machine_id: str, items: Sequence[RecipeItem], *, user_id: Optional[str] = None,
    ) -> OrderStatus:
        if not isinstance(machine_id, str) or not machine_id.strip():
            raise SalesError("INVALID_MACHINE", "机器编号必须为非空字符串")
        if user_id is not None and (not isinstance(user_id, str) or not user_id
                                    or user_id != user_id.strip()):
            raise SalesError("INVALID_USER", "用户编号必须为非空字符串且不含首尾空白")
        try:
            items = tuple(items)
        except TypeError as exc:
            raise SalesError("INVALID_ITEMS", "食材清单必须可迭代") from exc
        requested = self._quantities(items)
        validation = self._ingredients.validate_recipe(tuple(items))
        if not validation.valid:
            raise SalesError("INVALID_RECIPE", "配方校验失败", validation.errors)
        if self._quantities(validation.items) != requested:
            raise SalesError("INVALID_SNAPSHOT", "校验结果中的食材或份数与订单不一致")
        catalog = {item.ingredient_id: item for item in self._ingredients.get_ingredients()}
        snapshot_items: dict[str, ReservationItem] = {}
        prices: dict[str, int] = {}
        for item in validation.items:
            listed = catalog.get(item.ingredient_id)
            if listed is None or not listed.enabled or listed.ingredient_version != item.ingredient_version:
                raise SalesError("INGREDIENT_CHANGED", "食材规格已变化，请重新确认配方")
            if type(listed.unit_price) is not int or listed.unit_price < 0:
                raise SalesError("INVALID_PRICE", "食材每份单价必须为非负整数分")
            try:
                amount = Decimal(str(item.amount_per_serving))
                listed_amount = Decimal(str(listed.amount_per_serving))
            except InvalidOperation as exc:
                raise SalesError("INVALID_SNAPSHOT", "食材每份用量必须为有效数字") from exc
            if (not amount.is_finite() or not listed_amount.is_finite()
                    or amount <= 0 or amount != listed_amount
                    or not item.unit or item.unit != listed.unit or not _positive_int(item.ingredient_version)):
                raise SalesError("INVALID_SNAPSHOT", "校验结果中的食材用量、单位或版本无效")
            frozen_amount = int(amount) if amount == amount.to_integral_value() else amount
            snapshot_items[item.ingredient_id] = ReservationItem(
                item.ingredient_id, requested[item.ingredient_id], frozen_amount,
                item.unit, item.ingredient_version,
            )
            prices[item.ingredient_id] = listed.unit_price
        payable = sum(servings * prices[ingredient_id] for ingredient_id, servings in requested.items())
        try:
            checked = self._inventory.check_stock(tuple(snapshot_items.values()))
        except TimeoutError as exc:
            raise SalesError("STOCK_CHECK_PENDING", "暂时无法确认库存，请稍后重试；未创建订单") from exc
        if checked.code != "OK":
            message = ("库存不足，无法创建订单" if checked.code == "INSUFFICIENT_STOCK"
                       else f"库存检查未通过，无法创建订单（{checked.code}）")
            raise SalesError(checked.code, message, shortages=checked.shortages)
        if checked.stock_deducted is not False:
            raise SalesError("INVALID_INVENTORY_RESULT", "库存预检查结果无效，未创建订单")
        if not self._machine.is_sellable(machine_id):
            raise SalesError("MACHINE_UNAVAILABLE", "该机器当前不可售")
        with self._lock:
            order_id = uuid4().hex
            while order_id in self._orders:
                order_id = uuid4().hex
            snapshot = OrderSnapshot(
                order_id, machine_id, payable, tuple(snapshot_items.values()), tuple(prices.items()),
                user_id, validation.drink_id, validation.recipe_version,
            )
            order = _Order(snapshot)
            if self._order_registered is not None:
                self._order_registered(snapshot)
            self._orders[order_id] = order
        return order.view()

    @staticmethod
    def _quantities(items: Sequence[RecipeItem]) -> Counter[str]:
        if not items or any(
            not isinstance(getattr(item, "ingredient_id", None), str)
            or not item.ingredient_id.strip()
            or not _positive_int(getattr(item, "quantity", None)) for item in items
        ):
            raise SalesError("INVALID_ITEMS", "食材清单不能为空，份数必须为正整数")
        quantities: Counter[str] = Counter()
        for item in items:
            quantities[item.ingredient_id] += item.quantity
        return quantities

    def _get_order(self, order_id: str) -> _Order:
        if not isinstance(order_id, str) or not order_id.strip():
            raise SalesError("INVALID_ORDER", "订单编号必须为非空字符串")
        with self._lock:
            order = self._orders.get(order_id)
        if order is None:
            raise SalesError("ORDER_NOT_FOUND", "订单不存在")
        return order

    def get_order_snapshot(self, order_id: str) -> OrderSnapshot:
        return self._get_order(order_id).snapshot

    def reserve_order(self, order_id: str) -> OrderStatus:
        order = self._get_order(order_id)
        with order.lock:
            if order.order_status == "pending_payment":
                self._reserve(order)
            return order.view()

    def pay(self, order_id: str) -> OrderStatus:
        order = self._get_order(order_id)
        with order.lock:
            if order.order_status != "pending_payment" or not self._reserve(order):
                return order.view()
            order.order_status = "payment_pending"
            order.payment_status = "processing"
            try:
                result = self._payment.charge(order_id, order.snapshot.payable_amount)
            except TimeoutError:
                return order.view()
            self._apply_charge(order, result)
            return order.view()

    def cancel_order(self, order_id: str) -> OrderStatus:
        order = self._get_order(order_id)
        with order.lock:
            if order.order_status in ("pending_payment", "cancel_pending"):
                order.order_status = "cancel_pending"
                self._finish_cancel(order)
            return order.view()

    def get_order_status(self, order_id: str) -> OrderStatus:
        order = self._get_order(order_id)
        with order.lock:
            if order.error_code == "SALE_RECORD_PENDING":
                self._record_sale(order)
            elif order.order_status == "cancel_pending":
                self._finish_cancel(order)
            elif order.payment_status == "processing":
                self._apply_charge(order, self._query_payment(self._payment.get_charge, order_id))
            elif order.production_status == "unknown":
                self._poll_dispense(order)
            elif order.payment_status == "refund_pending":
                self._finish_refund(order)
            elif order.inventory_status == "settling":
                self._settle(order)
            elif order.inventory_status == "reserving":
                self._reserve(order)
            elif order.inventory_status == "releasing":
                if self._release(order) and order.payment_status == "failed":
                    order.order_status = "payment_failed"
                    order.error_code = "PAYMENT_FAILED"
            return order.view()

    def _finish_cancel(self, order: _Order) -> None:
        if order.inventory_status == "reserving":
            self._reserve(order)
        if order.inventory_status in ("reserving", "error"):
            return
        if self._release(order):
            order.order_status = "cancelled"
            order.error_code = None

    @staticmethod
    def _query_payment(query: Callable[[str], PaymentResult], order_id: str) -> PaymentResult:
        try:
            return query(order_id)
        except TimeoutError:
            return "PENDING"

    def _reserve(self, order: _Order) -> bool:
        if order.inventory_status == "reserved":
            return True
        try:
            result = self._inventory.reserve(order.snapshot.order_id, order.snapshot.items)
        except TimeoutError:
            order.inventory_status = "reserving"
            order.error_code = "RESERVATION_PENDING"
            return False
        order.shortages = result.shortages
        if result.code == "OK":
            order.inventory_status = "reserved"
            order.error_code = None
            return True
        if result.code == "ORDER_CONFLICT":
            order.inventory_status = "error"
            order.order_status = "inventory_exception"
        elif result.code in ("INSUFFICIENT_STOCK", "INVALID_SNAPSHOT", "UNIT_MISMATCH",
                              "INGREDIENT_NOT_FOUND", "INGREDIENT_DISABLED", "INVALID_USER_ID",
                              "INVALID_ORDER_ID", "INVALID_QUANTITY"):
            order.inventory_status = "not_reserved"
        else:
            order.inventory_status = "reserving"
        order.error_code = result.code
        return False

    def _apply_charge(self, order: _Order, result: PaymentResult) -> None:
        if result == "FAILED":
            order.order_status = "payment_failed_pending_release"
            order.payment_status = "failed"
            order.error_code = "PAYMENT_FAILED"
            if self._release(order):
                order.order_status = "payment_failed"
                order.error_code = "PAYMENT_FAILED"
        elif result == "SUCCESS":
            order.order_status = "paid"
            order.payment_status = "paid"
            self._start_dispense(order)

    def _start_dispense(self, order: _Order) -> None:
        now = self._clock()
        issued_at = datetime.fromtimestamp(now, timezone.utc).isoformat(
            timespec="milliseconds",
        ).replace("+00:00", "Z")
        order.not_found_deadline = now + self._max_delay_seconds + self._grace_seconds
        order.next_poll = now + 1
        order.production_status = "unknown"
        request = {
            "order_id": order.snapshot.order_id,
            "machineId": order.snapshot.machineId,
            "issuedAt": issued_at,
            "maxDelaySeconds": self._max_delay_seconds,
            "items": [
                {"ingredient_id": item.ingredient_id, self._machine_quantity_field: item.servings}
                for item in order.snapshot.items
            ],
        }
        try:
            result = self._machine.dispense(request)
        except TimeoutError:
            return
        self._apply_dispense(order, result)

    def _poll_dispense(self, order: _Order) -> None:
        now = self._clock()
        if now < order.next_poll:
            return
        order.next_poll = now + 1
        try:
            result = self._machine.get_dispense_result(order.snapshot.order_id)
        except TimeoutError:
            return
        if (result.status == "NOT_FOUND" and not order.saw_processing
                and now >= order.not_found_deadline):
            self._begin_refund(order, "DISPENSE_NOT_ACCEPTED")
        else:
            self._apply_dispense(order, result)

    def _apply_dispense(self, order: _Order, result: DispenseResult) -> None:
        if result.status == "SUCCESS":
            order.production_status = "success"
            order.consumed = result.consumed
            self._settle(order)
        elif result.status in ("FAILED_NO_CONSUMPTION", "DISPENSE_EXPIRED"):
            self._begin_refund(order, result.status)
        elif result.status == "PROCESSING":
            order.saw_processing = True
        elif result.status == "PARTIAL_CONSUMPTION":
            order.production_status = "partial_consumption"
            order.consumed = result.consumed
            order.error_code = result.status
            self._settle(order)

    def _settle(self, order: _Order) -> None:
        try:
            result = self._inventory.settle(order.snapshot.order_id)
        except TimeoutError:
            order.inventory_status = "settling"
            order.error_code = "STOCK_SETTLEMENT_PENDING"
            return
        if result.code == "OK":
            order.inventory_status = "settled"
            if order.production_status == "partial_consumption":
                order.order_status = "refund_pending"
                order.payment_status = "refund_pending"
                order.error_code = "PARTIAL_CONSUMPTION"
                self._finish_refund(order)
            else:
                order.order_status = "completed"
                order.error_code = None
                self._record_sale(order)
        elif result.code in ("CONFLICT_RETRY", "SYSTEM_ERROR", "PRODUCTION_PENDING"):
            order.inventory_status = "settling"
            order.error_code = "STOCK_SETTLEMENT_PENDING"
        else:
            order.inventory_status = "error"
            order.order_status = "inventory_exception"
            order.error_code = result.code

    def _record_sale(self, order: _Order) -> None:
        if self._sale_completed is None:
            return
        try:
            self._sale_completed(order.snapshot)
        except TimeoutError:
            order.error_code = "SALE_RECORD_PENDING"
        except SalesError as exc:
            order.error_code = exc.code
        else:
            order.error_code = None

    def _release(self, order: _Order) -> bool:
        if order.inventory_status in ("not_reserved", "released"):
            return True
        try:
            result = self._inventory.release_reservation(order.snapshot.order_id)
        except TimeoutError:
            order.inventory_status = "releasing"
            order.error_code = "STOCK_RELEASE_PENDING"
            return False
        if result.code in ("RELEASED", "ALREADY_RELEASED", "NO_ACTIVE_RESERVATION"):
            if result.stock_deducted is False:
                order.inventory_status = "released"
                return True
            order.inventory_status = "error"
            order.error_code = "INVALID_RELEASE_RESULT"
            return False
        if result.code == "CONFLICT_RETRY":
            order.inventory_status = "releasing"
        else:
            order.inventory_status = "error"
        order.error_code = result.code
        return False

    def _begin_refund(self, order: _Order, reason: str) -> None:
        order.production_status = "failed_no_consumption"
        order.payment_status = "refund_pending"
        order.order_status = "refund_pending"
        order.error_code = reason
        self._finish_refund(order)

    def _finish_refund(self, order: _Order) -> None:
        if order.inventory_status == "error":
            return
        order_id = order.snapshot.order_id
        if order.refund_started:
            result = self._query_payment(self._payment.get_refund, order_id)
        elif (order.production_status == "partial_consumption" and order.inventory_status == "settled") or self._release(order):
            order.refund_started = True
            try:
                result = self._payment.refund(order_id, order.snapshot.payable_amount)
            except TimeoutError:
                return
        else:
            return
        if result == "SUCCESS":
            order.payment_status = "refunded"
            order.order_status = "refunded"
            order.error_code = None
        elif result == "FAILED":
            order.error_code = "REFUND_FAILED"
