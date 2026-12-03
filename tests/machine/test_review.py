"""Stage 3 machine review and the restock retry contract."""
import unittest

from machine import models as m
from machine.service import MachineService


class MachineReviewTest(unittest.TestCase):
    def setUp(self):
        self.service = MachineService(clock=lambda: 1_700_000_000.0)
        self.service.register_machine('M01', 'demo', [
            {'slot_id': 'A1', 'sku_id': 'I001', 'capacity': 10, 'qty_ref': 5},
            {'slot_id': 'A2', 'sku_id': 'I002', 'capacity': 10, 'qty_ref': 5},
        ])

    def test_invalid_batch_restock_does_not_partially_change_slots(self):
        before = self.service.availability('M01')
        for second in ({'slot_id': 'UNKNOWN', 'servings': 1},
                       {'slot_id': 'A1', 'servings': 5}):
            with self.subTest(second=second), self.assertRaises(ValueError):
                self.service.restock('M01', [{'slot_id': 'A1', 'servings': 1}, second])
            self.assertEqual(self.service.availability('M01'), before)

    def test_duplicate_slot_identifiers_are_not_silently_overwritten(self):
        with self.assertRaises(ValueError):
            self.service.register_machine('DUP', 'demo', [
                {'slot_id': 'A', 'sku_id': 'I001', 'capacity': 10},
                {'slot_id': 'A', 'sku_id': 'I002', 'capacity': 10},
            ])
        self.assertFalse(self.service.is_sellable('DUP'))

    def test_invalid_timestamp_is_rejected_without_consumption(self):
        result = self.service.dispense({
            'order_id': 'BAD-TIME', 'machineId': 'M01', 'issuedAt': 'invalid',
            'maxDelaySeconds': 10, 'items': [{'ingredient_id': 'I001', 'servings': 1}],
        })
        self.assertEqual(result.status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(self.service.availability('M01')['slots'][0]['qty_ref'], 5)

    def test_malformed_items_are_rejected_without_attribute_errors(self):
        for index, items in enumerate(([None], ['ingredient_id'], {'ingredient_id': 1})):
            with self.subTest(items=items):
                result = self.service.dispense({
                    'order_id': f'BAD-ITEM-{index}', 'machineId': 'M01',
                    'issuedAt': '2023-11-14T22:13:20Z', 'items': items,
                })
                self.assertEqual(result.status, m.FAILED_NO_CONSUMPTION)
        self.assertEqual(self.service.availability('M01')['slots'][0]['qty_ref'], 5)

    def test_other_open_fault_keeps_its_slot_paused(self):
        first = self.service.report_fault('M01', 'JAM1', 'A1')
        self.service.report_fault('M01', 'JAM2', 'A2')
        self.service.resolve_ticket(first.ticket_id)
        self.assertFalse(self.service.is_sellable('M01'))
        self.assertEqual(self.service.availability('M01')['slots'][1]['sale_state'], m.PAUSED_FAULT)

    def test_restock_request_key_is_idempotent_and_conflicts_are_rejected(self):
        items = [{'slot_id': 'A1', 'servings': 1}]
        first = self.service.restock('M01', items, request_id='R1')
        self.assertEqual(self.service.restock('M01', items, request_id='R1'), first)
        self.assertEqual(self.service.availability('M01')['slots'][0]['qty_ref'], 6)
        with self.assertRaises(ValueError):
            self.service.restock('M01', [{'slot_id': 'A1', 'servings': 2}], request_id='R1')

    def test_fault_resolution_preserves_preexisting_slot_pause(self):
        slot = self.service._machines['M01'].slots['A1']
        for state in (m.DISABLED, m.PAUSED_RESTOCK):
            with self.subTest(state=state):
                slot.sale_state = state
                ticket = self.service.report_fault('M01', 'JAM', 'A1')
                self.service.resolve_ticket(ticket.ticket_id)
                self.assertEqual(slot.sale_state, state)
