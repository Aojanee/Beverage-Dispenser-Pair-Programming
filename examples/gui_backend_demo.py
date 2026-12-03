"""Export real backend responses for GUI development, without creating a window."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path

from beverage_backend.application import create_demo_application
from beverage_backend.gui_backend import IntegratedGUIBackend
from sales.sales import SalesError


def state(application):
    return {
        'inventory': application.inventory.list_inventory().data['items'],
        'machine': application.machine.availability(),
        'user_summary': application.inventory.get_user_summary(
            user_id=application.session_id).data,
    }


def transaction_case(mode):
    with create_demo_application() as app:
        backend = IntegratedGUIBackend(app)
        request = {'machine_id': 'M01', 'items': {'I001': 2, 'I003': 3}}
        order = backend.create_order(**request)
        created = asdict(order)
        if mode == 'CANCEL':
            result = backend.cancel_order(order.order_id)
            expected = ('cancelled', 'unpaid', 'not_started')
        else:
            app.raw_machine.plan_dispense(order.order_id, mode)
            result = backend.pay(order.order_id)
            expected = {
                'SUCCESS': ('completed', 'paid', 'success'),
                'FAIL': ('refunded', 'refunded', 'failed_no_consumption'),
                'PARTIAL': ('refunded', 'refunded', 'partial_consumption'),
            }[mode]
        actual = (result.order_status, result.payment_status, result.production_status)
        if actual != expected or result.payable_amount != 600:
            raise RuntimeError(f'Unexpected transaction result: {result}')
        return {'request': request, 'created_order': created,
                'result': asdict(result), 'after': state(app)}


def shortage_case():
    with create_demo_application() as app:
        backend = IntegratedGUIBackend(app)
        existing = []
        # Other customers hold eight servings of water; physical stock is unchanged.
        for _ in range(2):
            held = backend.create_order('M01', {'I001': 1, 'I003': 4})
            reservation = app.sales.reserve_order(held.order_id)
            if reservation.inventory_status != 'reserved':
                raise RuntimeError(f'Cannot prepare shortage example: {reservation}')
            existing.append(held.order_id)
        request = {'machine_id': 'M01', 'items': {'I001': 1, 'I003': 3}}
        before = state(app)
        try:
            backend.create_order(**request)
        except SalesError as error:
            if error.code != 'INSUFFICIENT_STOCK':
                raise
            if {r['drink_id'] for r in error.recommendations} != {
                    'D002', 'D004', 'D005', 'D006'}:
                raise RuntimeError('Unexpected available recipe recommendations') from error
            payload = {
                'code': error.code, 'message': str(error), 'errors': error.errors,
                'shortages': [asdict(item) for item in error.shortages],
                'recommendations': error.recommendations,
                'recommendation_error': error.recommendation_error,
            }
        else:
            raise RuntimeError('Insufficient stock unexpectedly created an order')
        after = state(app)
        if before != after:
            raise RuntimeError('Rejected creation changed stock, device or statistics')
        return {'request': request, 'existing_order_ids': existing,
                'new_order_created': False, 'error': payload,
                'before': before, 'after': after}


def build_samples():
    with create_demo_application() as app:
        backend = IntegratedGUIBackend(app)
        initial = {
            'machine_id': 'M01',
            'ingredients': [asdict(item) for item in backend.list_ingredients()],
            'available_recipes': backend.recommend_available_recipes('M01'),
            **state(app),
        }
        if len(initial['available_recipes']) != 6:
            raise RuntimeError('Expected six initial preset recipes')
    return {
        'sample_format_version': 1,
        'description': '真实后端方法输出的JSON快照；支付与设备模拟；每个案例独立初始化。',
        'usage': '供字段理解与界面开发参考；不是HTTP响应或正在运行的订单数据库。',
        'units': {'money': '人民币分', 'order_quantity': '整数份',
                  'inventory_and_shortage': 'ml/g/个'},
        'initial': initial,
        'scenarios': {
            'normal_purchase': transaction_case('SUCCESS'),
            'cancel_before_payment': transaction_case('CANCEL'),
            'failed_without_consumption': transaction_case('FAIL'),
            'partial_dispense_full_refund': transaction_case('PARTIAL'),
            'creation_insufficient_stock': shortage_case(),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        help='Write UTF-8 JSON to this path; otherwise print to the terminal')
    args = parser.parse_args()
    text = json.dumps(build_samples(), ensure_ascii=False, indent=2) + '\n'
    if args.output is None:
        print(text, end='')
    else:
        args.output.write_text(text, encoding='utf-8')
        print(f'Wrote backend samples: {args.output}')


if __name__ == '__main__':
    main()
