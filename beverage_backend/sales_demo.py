"""A complete four-module transaction demo with simulated payments/equipment."""
import json

from sales.sales import RecipeItem
from .application import create_demo_application


def main():
    with create_demo_application() as app:
        outcomes = []
        for mode in ('SUCCESS', 'PARTIAL', 'FAIL'):
            order = app.sales.create_order('M01', [RecipeItem('I001', 2), RecipeItem('I003', 3)])
            app.raw_machine.plan_dispense(order.order_id, mode)
            result = app.sales.pay(order.order_id)
            expected = 'completed' if mode == 'SUCCESS' else 'refunded'
            assert result.order_status == expected, result
            outcomes.append({'mode': mode, 'order_id': order.order_id, 'amount_cents': result.payable_amount,
                             'order': result.order_status, 'payment': result.payment_status,
                             'production': result.production_status, 'inventory': result.inventory_status})
            for ticket in app.raw_machine.list_tickets():
                if ticket['status'] != 'RESOLVED':
                    app.raw_machine.resolve_ticket(ticket['ticket_id'])
        cancelled = app.sales.create_order('M01', [RecipeItem('I001', 1)])
        assert app.sales.cancel_order(cancelled.order_id).order_status == 'cancelled'
        summary = app.inventory.get_user_summary(user_id=app.session_id)
        assert summary.data['buy_count'] == 1 and summary.data['total_amount_cents'] == 600
        print(json.dumps({'scope': '四模块真实联调，支付和设备模拟；部分出料按实扣库并全额模拟退款',
                          'orders': outcomes, 'cancelled_order': cancelled.order_id,
                          'user_summary': summary.data, 'inventory': app.inventory.list_inventory().data['items'],
                          'ledger': app.inventory.get_ledger().data['items']}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
