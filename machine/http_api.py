"""标准库 HTTP 适配器：把 MachineService 暴露为 REST 接口。

只依赖标准库，方便和销售端的 Python 进程分开启动联调。
"""

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import models as m
from .service import MachineService

_DISPENSE = re.compile(r"/dispense/([^/]+)")
_AVAILABILITY = re.compile(r"/machines/([^/]+)/availability")
_RESTOCK = re.compile(r"/machines/([^/]+)/restock")
_FAULTS = re.compile(r"/machines/([^/]+)/faults")
_RESOLVE = re.compile(r"/tickets/([^/]+)/resolve")


def _dispense_payload(result: m.DispenseResult) -> dict:
    return {
        "order_id": result.order_id,
        "status": result.status,
        "consumed": [item.to_dict() for item in result.consumed],
        "fail_reason": result.fail_reason,
    }


def make_handler(service: MachineService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "MachineService/0.1"

        # ---------------------------------------------------------------- GET
        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/health":
                return self._json(200, {"status": "ok"})

            if path == "/machines":
                return self._json(200, {"items": service.list_machines()})

            if path == "/dispense":
                return self._json(405, {"code": "METHOD_NOT_ALLOWED"})

            match = _DISPENSE.fullmatch(path)
            if match:
                order_id = unquote(match.group(1))
                result = service.get_dispense_result(order_id)
                if result.status == m.NOT_FOUND:
                    return self._json(404, {"code": "DISPENSE_NOT_FOUND", "order_id": order_id})
                if result.status == m.DISPENSE_EXPIRED:
                    return self._json(410, _dispense_payload(result))
                return self._json(200, _dispense_payload(result))

            match = _AVAILABILITY.fullmatch(path)
            if match:
                try:
                    return self._json(200, service.availability(unquote(match.group(1))))
                except LookupError as exc:
                    return self._json(404, {"code": "MACHINE_NOT_FOUND", "message": str(exc)})

            if path == "/tickets":
                return self._json(200, {"items": service.list_tickets()})

            return self._json(404, {"code": "NOT_FOUND"})

        # ---------------------------------------------------------------- POST
        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            payload = self._body()

            if path == "/dispense":
                try:
                    result = service.dispense(payload)
                except ValueError as exc:
                    return self._json(400, {"code": "INVALID_REQUEST", "message": str(exc)})
                code = 410 if result.status == m.DISPENSE_EXPIRED else 200
                return self._json(code, _dispense_payload(result))

            match = _RESTOCK.fullmatch(path)
            if match:
                machine_id = unquote(match.group(1))
                items = payload.get("items") or []
                try:
                    changed = service.restock(machine_id, items, payload.get("operator", "demo"),
                                              request_id=payload.get("request_id"))
                except LookupError as exc:
                    return self._json(404, {"code": "MACHINE_NOT_FOUND", "message": str(exc)})
                except ValueError as exc:
                    return self._json(400, {"code": "INVALID_RESTOCK", "message": str(exc)})
                return self._json(200, {"items": changed})

            match = _FAULTS.fullmatch(path)
            if match:
                machine_id = unquote(match.group(1))
                try:
                    ticket = service.report_fault(
                        machine_id,
                        payload.get("fault_code", "UNKNOWN"),
                        payload.get("slot_id"),
                        payload.get("operator", "demo"),
                    )
                except LookupError as exc:
                    return self._json(404, {"code": "MACHINE_NOT_FOUND", "message": str(exc)})
                return self._json(201, ticket.to_dict())

            match = _RESOLVE.fullmatch(path)
            if match:
                try:
                    ticket = service.resolve_ticket(
                        unquote(match.group(1)),
                        payload.get("resolution", "fixed"),
                        payload.get("operator", "demo"),
                    )
                except LookupError as exc:
                    return self._json(404, {"code": "TICKET_NOT_FOUND", "message": str(exc)})
                return self._json(200, ticket)

            return self._json(404, {"code": "NOT_FOUND"})

        # ------------------------------------------------------------- helpers
        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return {}
            return payload if isinstance(payload, dict) else {}

        def _json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


def serve(service: MachineService, host: str = "127.0.0.1", port: int = 8005) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(service))
    print("机器维护服务已启动: http://%s:%d" % (host, port))
    print("  POST /dispense")
    print("  GET  /dispense/{order_id}")
    print("  GET  /machines/{machine_id}/availability")
    print("  POST /machines/{machine_id}/restock")
    print("  POST /machines/{machine_id}/faults")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
