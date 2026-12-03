"""Single-machine composition: measured consumption and resumable restocking."""
import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from threading import RLock

from data_maintenance.models import OperationResult, utc_now_iso
from machine import models as m
from machine.service import MachineService
from .inventory import _positive, _text


def build_machine(inventory, *, machine_id='M01', capacity_servings=20, clock=None):
    """Initialize one slot per ingredient from whole physical servings."""
    _positive(capacity_servings, 'capacity_servings')
    with inventory.db.reader() as conn:
        active = conn.execute("SELECT 1 FROM reservations WHERE status = 'RESERVED' LIMIT 1").fetchone()
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'integration_restock_operations'").fetchone()
        pending = table and conn.execute(
            "SELECT 1 FROM integration_restock_operations WHERE state != 'COMPLETE' LIMIT 1"
        ).fetchone()
        if active or pending:
            raise ValueError('cannot reconstruct physical state while reservations or restocks are unresolved')
    slots = []
    for index, ingredient in enumerate(inventory.catalog.all(), 1):
        result = inventory.get_available_stock(ingredient.ingredient_id)
        if not result.success:
            raise ValueError('inventory must be initialized before the machine')
        stock = result.data['item']
        if stock['unit'] != ingredient.unit or stock['stock_qty'] % ingredient.amount_per_serving:
            raise ValueError('physical stock does not match the slot serving specification')
        qty = stock['stock_qty'] // ingredient.amount_per_serving
        if qty > capacity_servings:
            raise ValueError('initial physical stock exceeds slot capacity')
        slots.append({'slot_id': f'A{index}', 'sku_id': ingredient.ingredient_id,
                      'capacity': capacity_servings, 'qty_ref': qty,
                      'amount_per_serving': ingredient.amount_per_serving, 'unit': ingredient.unit})
    machine = MachineService(**({'clock': clock} if clock is not None else {}))
    registered = machine.register_machine(machine_id, '集成演示', slots)
    for slot in registered.slots.values():
        if not inventory.catalog.get(slot.sku_id).enabled:
            slot.sale_state = m.DISABLED
    return machine


class MachineInventoryCoordinator:
    """Use this facade for integrated production/restocks, not standalone HTTP.

    A restock has durable progress in SQLite, but machine reference values and
    idempotency records remain in the same live MachineService instance.
    """

    def __init__(self, machine, inventory, machine_id='M01'):
        self.machine = machine
        self.inventory = inventory
        self.machine_id = machine_id
        self._lock = RLock()
        slots = machine.availability(machine_id)['slots']
        if len({s['sku_id'] for s in slots}) != len(slots):
            raise ValueError('integrated demo requires one slot per ingredient')
        for slot in slots:
            _positive(slot.get('amount_per_serving'), 'slot amount_per_serving')
            _text(slot.get('unit'), 'slot unit')
        with inventory.db.transaction() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS integration_restock_operations (
                request_id TEXT PRIMARY KEY, machine_id TEXT NOT NULL,
                request_json TEXT NOT NULL, plan_json TEXT NOT NULL,
                state TEXT NOT NULL, last_error TEXT,
                result_json TEXT, updated_at TEXT NOT NULL
            )''')

    def _pending(self):
        with self.inventory.db.reader() as conn:
            return conn.execute(
                "SELECT 1 FROM integration_restock_operations WHERE machine_id = ? AND state != 'COMPLETE' LIMIT 1",
                (self.machine_id,),
            ).fetchone() is not None

    def availability(self):
        result = self.machine.availability(self.machine_id)
        result['restock_pending'] = self._pending()
        result['sellable'] = self.is_sellable(self.machine_id)
        return result

    def is_sellable(self, machine_id):
        with self._lock:
            if machine_id != self.machine_id or self._pending() or not self.machine.is_sellable(machine_id):
                return False
            for slot in self.machine.availability(machine_id)['slots']:
                current = self.inventory.catalog.get(slot['sku_id'])
                if (current and current.enabled and slot['sellable']
                        and current.unit == slot['unit']
                        and current.amount_per_serving == slot['amount_per_serving']):
                    return True
            return False

    def get_dispense_result(self, order_id):
        with self._lock:
            return self.machine.get_dispense_result(order_id)

    def _refuse(self, order_id, reason):
        return self.machine.reject_dispense(order_id, self.machine_id, reason)

    def dispense(self, request):
        with self._lock:
            if not isinstance(request, Mapping):
                raise ValueError('request must be an object')
            order_id = _text(request.get('order_id', request.get('orderId')), 'order_id')
            existing = self.get_dispense_result(order_id)
            if existing.status != m.NOT_FOUND:
                return existing
            if self._pending():
                return self._refuse(order_id, 'RESTOCK_PENDING')
            if request.get('machineId', request.get('machine_id')) != self.machine_id:
                return self._refuse(order_id, 'MACHINE_MISMATCH')
            reservation = self.inventory.get_reservation(order_id)
            if not reservation.success or reservation.data['reservation']['status'] != 'RESERVED':
                return self._refuse(order_id, 'NO_ACTIVE_RESERVATION')
            saved = reservation.data['reservation']['items']
            try:
                quantities = Counter()
                if not isinstance(request.get('items'), list) or not request['items']:
                    raise ValueError('items must be a non-empty list')
                for item in request['items']:
                    if not isinstance(item, Mapping):
                        raise ValueError('each item must be an object')
                    quantities[_text(item.get('ingredient_id'), 'ingredient_id')] += _positive(
                        item.get('servings', item.get('quantity')), 'servings')
                if quantities != Counter({i['ingredient_id']: i['servings'] for i in saved}):
                    raise ValueError('request does not match the reservation')
                slots = {s['sku_id']: s for s in self.machine.availability(self.machine_id)['slots']}
                for item in saved:
                    slot = slots.get(item['ingredient_id'])
                    if (not slot or slot['unit'] != item['unit']
                            or slot['amount_per_serving'] != item['amount_per_serving']):
                        raise ValueError('slot calibration does not match the order snapshot')
            except ValueError as exc:
                return self._refuse(order_id, str(exc))
            return self.machine.dispense(deepcopy(request))

    def settle_production(self, order_id):
        """Settle only a known result. Payment/refund policy belongs to sales."""
        with self._lock:
            result = self.get_dispense_result(order_id)
            if result.status in {m.PROCESSING, m.NOT_FOUND}:
                return OperationResult(False, 'PRODUCTION_PENDING', '制作结果仍需查询', order_id=order_id)
            reservation = self.inventory.get_reservation(order_id)
            if not reservation.success:
                return reservation
            if result.order_id != order_id:
                return OperationResult(False, 'INVALID_MACHINE_RESULT', '制作结果订单号不匹配', order_id=order_id)
            if result.status in {m.FAILED_NO_CONSUMPTION, m.DISPENSE_EXPIRED} and not result.consumed:
                return self.inventory.release_reservation(order_id)
            if result.status not in {m.SUCCESS, m.PARTIAL_CONSUMPTION}:
                return OperationResult(False, 'INVALID_MACHINE_RESULT', '制作状态与消耗矛盾', order_id=order_id)
            snapshots = {i['ingredient_id']: i for i in reservation.data['reservation']['items']}
            slots = {s['slot_id']: s for s in self.machine.availability(self.machine_id)['slots']}
            quantities = Counter()
            try:
                for used in result.consumed:
                    slot = slots.get(used.slotId)
                    if not slot or slot['sku_id'] != used.skuId or used.skuId not in snapshots:
                        raise ValueError('consumed slot/ingredient is not in this order')
                    if (slot['unit'] != snapshots[used.skuId]['unit']
                            or slot['amount_per_serving'] != snapshots[used.skuId]['amount_per_serving']):
                        raise ValueError('consumed slot calibration differs from the order snapshot')
                    quantities[used.skuId] += _positive(used.servings, 'consumed servings')
                if not quantities or any(n > snapshots[i]['servings'] for i, n in quantities.items()):
                    raise ValueError('actual consumption is empty or exceeds the reservation')
                if result.status == m.SUCCESS and quantities != Counter({i: s['servings'] for i, s in snapshots.items()}):
                    raise ValueError('SUCCESS must account for the full order')
            except (ValueError, AttributeError, TypeError) as exc:
                return OperationResult(False, 'INVALID_MACHINE_RESULT', str(exc), order_id=order_id)
            return self.inventory.settle_consumption(order_id=order_id, actual_items=[
                {'ingredient_id': ingredient_id, 'consumed_amount': n * snapshots[ingredient_id]['amount_per_serving'],
                 'unit': snapshots[ingredient_id]['unit']}
                for ingredient_id, n in quantities.items()
            ])

    def restock_status(self, request_id):
        with self.inventory.db.reader() as conn:
            row = conn.execute('SELECT * FROM integration_restock_operations WHERE request_id = ?',
                               (request_id,)).fetchone()
        if row is None:
            return None
        return {**dict(row), 'plan': json.loads(row['plan_json'])}

    def _mark(self, request_id, state, error=None, result=None):
        with self.inventory.db.transaction() as conn:
            conn.execute('''UPDATE integration_restock_operations
                SET state = ?, last_error = ?, result_json = ?, updated_at = ? WHERE request_id = ?''',
                (state, error, json.dumps(result, ensure_ascii=False) if result is not None else None,
                 utc_now_iso(), request_id))

    @staticmethod
    def _key(*parts):
        return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()

    def restock(self, request_id, items, operator='demo'):
        with self._lock:
            _text(request_id, 'request_id')
            _text(operator, 'operator')
            if not isinstance(items, list) or not items:
                raise ValueError('restock items must be a non-empty list')
            totals = Counter()
            for item in items:
                if not isinstance(item, Mapping):
                    raise ValueError('each restock item must be an object')
                totals[_text(item.get('slot_id'), 'slot_id')] += _positive(item.get('servings'), 'servings')
            canonical = json.dumps([self.machine_id, operator, sorted(totals.items())], ensure_ascii=False)
            existing = self.restock_status(request_id)
            if existing is not None and existing['request_json'] != canonical:
                return OperationResult(False, 'ORDER_CONFLICT', '同一补货编号对应不同内容')
            if existing is None:
                if self._pending():
                    return OperationResult(False, 'RESTOCK_PENDING', '请先处理上一笔未完成补货')
                slots = {s['slot_id']: s for s in self.machine.availability(self.machine_id)['slots']}
                plan = []
                for slot_id, n in sorted(totals.items()):
                    slot = slots.get(slot_id)
                    if not slot or slot['qty_ref'] + n > slot['capacity']:
                        raise ValueError('unknown slot or capacity exceeded')
                    current = self.inventory.catalog.get(slot['sku_id'])
                    if (not current or current.unit != slot['unit']
                            or current.amount_per_serving != slot['amount_per_serving']):
                        raise ValueError('slot calibration requires explicit reconciliation')
                    plan.append({'slot_id': slot_id, 'ingredient_id': slot['sku_id'], 'servings': n,
                                 'qty': n * slot['amount_per_serving'], 'unit': slot['unit'],
                                 'stock_request_id': 'stage3-stock:' + self._key(request_id, self.machine_id, slot_id)})
                with self.inventory.db.transaction() as conn:
                    conn.execute('''INSERT INTO integration_restock_operations
                        (request_id,machine_id,request_json,plan_json,state,updated_at)
                        VALUES (?,?,?,?,?,?)''',
                        (request_id, self.machine_id, canonical, json.dumps(plan, ensure_ascii=False), 'DATA_PENDING', utc_now_iso()))
                existing = self.restock_status(request_id)
            if existing['state'] == 'COMPLETE':
                return OperationResult(True, 'ALREADY_APPLIED', '补货已完成，本次没有再次增加', data=existing)
            plan = existing['plan']
            state = 'DATA_PENDING'
            try:
                for entry in plan:
                    result = self.inventory.restock(request_id=entry['stock_request_id'],
                        ingredient_id=entry['ingredient_id'], qty=entry['qty'], operator=operator)
                    if not result.success:
                        raise RuntimeError(f'{result.code}: {result.message}')
                state = 'MACHINE_PENDING'
                self._mark(request_id, state)
                changed = self.machine.restock(self.machine_id,
                    [{'slot_id': e['slot_id'], 'servings': e['servings']} for e in plan], operator,
                    request_id='stage3-machine:' + self._key(request_id, self.machine_id))
                self._mark(request_id, 'COMPLETE', result=changed)
                return OperationResult(True, 'OK', '两端补货已完成', data=self.restock_status(request_id))
            except Exception as exc:
                self._mark(request_id, state, f'{type(exc).__name__}: {exc}')
                return OperationResult(False, 'RESTOCK_PENDING', '补货未完全确认，保留原编号查询或重试',
                                       data=self.restock_status(request_id))
