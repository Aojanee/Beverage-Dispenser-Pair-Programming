from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .catalog import IngredientCatalog
from .service import DataMaintenanceService


def _print_result(label: str, result) -> None:
    print(f"\n## {label}")
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Data maintenance demo")
    parser.add_argument("--db", default="demo-data-maintenance.sqlite3")
    args = parser.parse_args(argv)

    samples = Path(__file__).resolve().parent.parent / "samples"
    catalog = IngredientCatalog.from_json_file(samples / "demo_catalog.json")
    service = DataMaintenanceService(args.db, catalog)
    inventory = json.loads(
        (samples / "demo_inventory.json").read_text(encoding="utf-8")
    )
    seed = service.seed_inventory(inventory, overwrite=False)
    if not seed.success:
        raise RuntimeError(seed.message)

    order_id = f"DEMO-{int(time.time() * 1000)}"
    items = [
        {
            "ingredient_id": "COFFEE_LIQUID",
            "servings": 2,
            "amount_per_serving": 30,
            "unit": "ml",
            "ingredient_version": 1,
            "recipe_version": 1,
        },
        {
            "ingredient_id": "PEARL",
            "servings": 1,
            "amount_per_serving": 20,
            "unit": "g",
            "ingredient_version": 1,
            "recipe_version": 1,
        },
    ]

    _print_result(
        "库存检查",
        service.check_stock(items),
    )
    _print_result(
        "创建预留",
        service.reserve_stock(order_id=order_id, user_id="demo-user", items=items),
    )
    _print_result(
        "重复预留（幂等）",
        service.reserve_stock(order_id=order_id, user_id="demo-user", items=items),
    )
    _print_result(
        "制作后按实际消耗结算",
        service.settle_consumption(
            order_id=order_id,
            actual_items=[
                {
                    "ingredient_id": "COFFEE_LIQUID",
                    "consumed_amount": 55,
                    "unit": "ml",
                },
                {
                    "ingredient_id": "PEARL",
                    "consumed_amount": 20,
                    "unit": "g",
                },
            ],
        ),
    )
    _print_result(
        "记录销售事实",
        service.record_completed_sale(
            order_id=order_id,
            user_id="demo-user",
            drink_id="CUSTOM_COFFEE_PEARL",
            amount_cents=1200,
        ),
    )
    _print_result(
        "用户统计",
        service.get_user_summary(user_id="demo-user"),
    )
    _print_result(
        "结算后再次释放",
        service.release_reservation(order_id),
    )
    print(f"\nDemo database: {Path(args.db).resolve()}")


if __name__ == "__main__":
    main()

