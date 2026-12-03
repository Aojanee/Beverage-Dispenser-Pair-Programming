"""演示脚本：把机器维护模块的几条主路径跑一遍。

    python -m machine.demo           # 只跑演示
    python -m machine.demo --serve   # 跑完演示后启动 HTTP 服务（默认 127.0.0.1:8005）
"""

import json
import sys
from datetime import datetime, timezone

from .http_api import serve
from .service import MachineService


def _issued(seconds_ago: float = 0.0) -> str:
    stamp = datetime.now(timezone.utc).timestamp() - seconds_ago
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _request(order_id: str, items, seconds_ago: float = 0.0) -> dict:
    return {
        "order_id": order_id,
        "machineId": "M01",
        "issuedAt": _issued(seconds_ago),
        "maxDelaySeconds": 10,
        "items": items,
    }


def _show(title: str) -> None:
    print("\n" + "-" * 58)
    print(title)


def _print(result) -> None:
    print(json.dumps(
        {
            "status": result.status,
            "consumed": [item.to_dict() for item in result.consumed],
            "fail_reason": result.fail_reason,
        },
        ensure_ascii=False,
    ))


def build_service() -> MachineService:
    service = MachineService()
    service.register_machine("M01", "一号楼 1F 大厅", [
        {"slot_id": "A1", "sku_id": "ING_COLA", "capacity": 10, "qty_ref": 5},
        {"slot_id": "A2", "sku_id": "ING_SODA", "capacity": 10, "qty_ref": 3},
        {"slot_id": "A3", "sku_id": "ING_TEA", "capacity": 10, "qty_ref": 1},
    ])
    return service


def run_demo(service: MachineService) -> None:
    _show("1. 正常出杯：SUCCESS，货道余量 5 -> 4")
    _print(service.dispense(_request("ORDER-1", [{"ingredient_id": "ING_COLA", "servings": 1}])))
    print("A1 qty_ref =", service.availability("M01")["slots"][0]["qty_ref"])

    _show("2. 同一个订单号重复请求：返回首次结果，不重复扣料")
    _print(service.dispense(_request("ORDER-1", [{"ingredient_id": "ING_COLA", "servings": 1}])))
    print("A1 qty_ref =", service.availability("M01")["slots"][0]["qty_ref"])

    _show("3. 按订单号查询：存在返回结果，不存在返回 NOT_FOUND")
    _print(service.get_dispense_result("ORDER-1"))
    _print(service.get_dispense_result("ORDER-NOT-EXIST"))

    _show("4. 余量不足：FAILED_NO_CONSUMPTION，不扣料")
    _print(service.dispense(_request("ORDER-2", [{"ingredient_id": "ING_COLA", "servings": 99}])))
    print("A1 qty_ref =", service.availability("M01")["slots"][0]["qty_ref"])

    _show("5. 请求迟到 20 秒：DISPENSE_EXPIRED，不扣料")
    _print(service.dispense(_request("ORDER-3", [{"ingredient_id": "ING_COLA", "servings": 1}], seconds_ago=20)))
    print("A1 qty_ref =", service.availability("M01")["slots"][0]["qty_ref"])

    _show("6. 设备故障：FAILED_NO_CONSUMPTION，机器停售并生成工单")
    service.plan_dispense("ORDER-4", "FAIL")
    _print(service.dispense(_request("ORDER-4", [{"ingredient_id": "ING_SODA", "servings": 1}])))
    print("is_sellable =", service.is_sellable("M01"))
    print("工单 =", json.dumps(service.list_tickets()[-1], ensure_ascii=False))

    _show("7. 维修完成：工单 RESOLVED，机器恢复可售")
    ticket_id = service.list_tickets()[-1]["ticket_id"]
    service.resolve_ticket(ticket_id)
    print("工单状态 =", service.list_tickets()[-1]["status"])
    print("is_sellable =", service.is_sellable("M01"))

    _show("8. 补货：售罄货道补货后恢复 ON_SALE")
    _print(service.dispense(_request("ORDER-5", [{"ingredient_id": "ING_TEA", "servings": 1}])))
    print("补货前 =", json.dumps(service.availability("M01")["slots"][2], ensure_ascii=False))
    service.restock("M01", [{"slot_id": "A3", "servings": 4}], operator="restocker-01")
    print("补货后 =", json.dumps(service.availability("M01")["slots"][2], ensure_ascii=False))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    service = build_service()
    run_demo(service)
    if "--serve" in argv:
        serve(service)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())