from __future__ import annotations

import json
import shutil
import threading
import unittest
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from data_maintenance.catalog import IngredientCatalog
from data_maintenance.http_server import create_handler
from data_maintenance.service import DataMaintenanceService


class HttpServerTest(unittest.TestCase):
    def setUp(self) -> None:
        temp_root = Path(__file__).with_name("tmp")
        temp_root.mkdir(exist_ok=True)
        self.case_dir = temp_root / uuid.uuid4().hex
        self.case_dir.mkdir()
        catalog = IngredientCatalog(
            [
                {
                    "ingredient_id": "COFFEE",
                    "name": "咖啡液",
                    "unit": "ml",
                    "amount_per_serving": 30,
                    "version": 1,
                    "enabled": True,
                }
            ]
        )
        service = DataMaintenanceService(
            self.case_dir / "http.sqlite3",
            catalog,
        )
        service.seed_inventory(
            [
                {
                    "ingredient_id": "COFFEE",
                    "display_name": "咖啡液",
                    "unit": "ml",
                    "stock_qty": 100,
                    "safety_stock": 20,
                }
            ]
        )
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            create_handler(service),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.case_dir, ignore_errors=True)

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload

    def test_health_inventory_and_reservation_over_http(self) -> None:
        health = self.request("GET", "/health")
        self.assertTrue(health["ok"])

        inventory = self.request("GET", "/inventory")
        self.assertTrue(inventory["success"])
        self.assertEqual("COFFEE", inventory["data"]["items"][0]["ingredient_id"])

        reservation = self.request(
            "POST",
            "/reservations",
            {
                "order_id": "HTTP-ORDER-1",
                "user_id": "HTTP-USER",
                "items": [
                    {
                        "ingredient_id": "COFFEE",
                        "servings": 2,
                        "amount_per_serving": 30,
                        "unit": "ml",
                        "ingredient_version": 1,
                        "recipe_version": 1,
                    }
                ],
            },
        )
        self.assertTrue(reservation["success"], reservation["message"])
        self.assertEqual("RESERVED", reservation["code"])

        released = self.request(
            "POST",
            "/reservations/HTTP-ORDER-1/release",
            {},
        )
        self.assertTrue(released["success"])
        self.assertEqual("RELEASED", released["code"])


if __name__ == "__main__":
    unittest.main()

