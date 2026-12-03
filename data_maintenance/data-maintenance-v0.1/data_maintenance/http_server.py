from __future__ import annotations

import argparse
import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .catalog import IngredientCatalog
from .errors import Code
from .models import OperationResult
from .service import DataMaintenanceService


MAX_BODY_BYTES = 1_000_000


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ).encode("utf-8")


def create_handler(service: DataMaintenanceService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "DataMaintenance/0.1"

        def log_message(self, format: str, *args: Any) -> None:
            print(f"{self.address_string()} - {format % args}")

        def _send_json(self, status: int, payload: Any) -> None:
            body = _json_bytes(payload)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_result(self, result: OperationResult) -> None:
            self._send_json(HTTPStatus.OK, result.to_dict())

        def _read_json(self) -> dict[str, Any]:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0:
                return {}
            if content_length > MAX_BODY_BYTES:
                raise ValueError("request body is too large")
            raw = self.rfile.read(content_length)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid JSON body: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")
            return payload

        def do_GET(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                query = parse_qs(parsed.query)

                if path == "/health":
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "service": "data-maintenance", "version": "0.1"},
                    )
                    return
                if path == "/inventory":
                    ids = [
                        value
                        for comma_values in query.get("ingredient_ids", [])
                        for value in comma_values.split(",")
                        if value
                    ]
                    self._send_result(service.list_inventory(ids or None))
                    return
                if path == "/inventory/low-stock":
                    self._send_result(service.list_inventory(low_stock_only=True))
                    return
                if path.startswith("/inventory/"):
                    ingredient_id = unquote(path.split("/", 2)[2])
                    self._send_result(service.get_available_stock(ingredient_id))
                    return
                if path.startswith("/reservations/"):
                    order_id = unquote(path.split("/", 2)[2])
                    self._send_result(service.get_reservation(order_id))
                    return
                if path == "/ledger":
                    ingredient_id = _first(query, "ingredient_id")
                    order_id = _first(query, "order_id")
                    limit = int(_first(query, "limit") or "100")
                    self._send_result(
                        service.get_ledger(
                            ingredient_id=ingredient_id,
                            order_id=order_id,
                            limit=limit,
                        )
                    )
                    return
                match = re.fullmatch(r"/users/([^/]+)/summary", path)
                if match:
                    user_id = unquote(match.group(1))
                    self._send_result(
                        service.get_user_summary(
                            user_id=user_id,
                            start=_first(query, "start"),
                            end=_first(query, "end"),
                        )
                    )
                    return
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"success": False, "code": "NOT_FOUND", "message": "route not found"},
                )
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "success": False,
                        "code": "INVALID_REQUEST",
                        "message": str(exc),
                    },
                )
            except Exception as exc:  # defensive boundary for the demo server
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "success": False,
                        "code": Code.SYSTEM_ERROR,
                        "message": str(exc),
                    },
                )

        def do_POST(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                body = self._read_json()

                if path == "/inventory/check":
                    self._send_result(service.check_stock(body.get("items", [])))
                    return
                if path == "/reservations":
                    self._send_result(
                        service.reserve_stock(
                            order_id=body.get("order_id"),
                            user_id=body.get("user_id"),
                            items=body.get("items", []),
                        )
                    )
                    return
                match = re.fullmatch(r"/reservations/([^/]+)/release", path)
                if match:
                    self._send_result(
                        service.release_reservation(unquote(match.group(1)))
                    )
                    return
                match = re.fullmatch(r"/reservations/([^/]+)/settle", path)
                if match:
                    self._send_result(
                        service.settle_consumption(
                            order_id=unquote(match.group(1)),
                            actual_items=body.get("actual_items"),
                        )
                    )
                    return
                if path == "/restocks":
                    self._send_result(
                        service.restock(
                            request_id=body.get("request_id"),
                            ingredient_id=body.get("ingredient_id"),
                            qty=body.get("qty"),
                            operator=body.get("operator"),
                        )
                    )
                    return
                if path == "/stock-adjustments":
                    self._send_result(
                        service.adjust_stock(
                            request_id=body.get("request_id"),
                            ingredient_id=body.get("ingredient_id"),
                            delta_qty=body.get("delta_qty"),
                            operator=body.get("operator"),
                            reason=body.get("reason"),
                        )
                    )
                    return
                if path == "/sales":
                    self._send_result(
                        service.record_completed_sale(
                            order_id=body.get("order_id"),
                            user_id=body.get("user_id"),
                            drink_id=body.get("drink_id"),
                            amount_cents=body.get("amount_cents"),
                            sold_at=body.get("sold_at"),
                        )
                    )
                    return
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"success": False, "code": "NOT_FOUND", "message": "route not found"},
                )
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "success": False,
                        "code": "INVALID_REQUEST",
                        "message": str(exc),
                    },
                )
            except Exception as exc:  # defensive boundary for the demo server
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "success": False,
                        "code": Code.SYSTEM_ERROR,
                        "message": str(exc),
                    },
                )

    return Handler


def _first(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    return values[0] if values else None


def _seed_demo(service: DataMaintenanceService, samples_dir: Path) -> None:
    catalog_path = samples_dir / "demo_catalog.json"
    inventory_path = samples_dir / "demo_inventory.json"
    if catalog_path.exists():
        for item in json.loads(catalog_path.read_text(encoding="utf-8")):
            service.catalog.upsert(item)
    if inventory_path.exists():
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        result = service.seed_inventory(inventory, overwrite=False)
        if not result.success:
            raise RuntimeError(result.message)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Data maintenance HTTP API (v0.1)")
    parser.add_argument("--db", default="data-maintenance.sqlite3")
    parser.add_argument("--catalog", help="ingredient catalog JSON file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--seed-demo", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    samples_dir = Path(__file__).resolve().parent.parent / "samples"
    if args.catalog:
        catalog = IngredientCatalog.from_json_file(args.catalog)
    else:
        catalog = IngredientCatalog()

    service = DataMaintenanceService(args.db, catalog)
    if args.seed_demo:
        _seed_demo(service, samples_dir)

    server = ThreadingHTTPServer(
        (args.host, args.port),
        create_handler(service),
    )
    print(f"Data maintenance API listening on http://{args.host}:{args.port}")
    print(f"Database: {Path(args.db).resolve()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

