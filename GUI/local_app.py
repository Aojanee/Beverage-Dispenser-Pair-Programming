"""Local browser GUI gateway. Business decisions remain in the integrated backend."""
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock
from uuid import uuid4
from urllib.parse import urlsplit, unquote
import json
import mimetypes
import webbrowser

from beverage_backend.application import create_demo_application
from beverage_backend.gui_backend import IntegratedGUIBackend
from sales.sales import SalesError

HERE = Path(__file__).resolve().parent
TERMINAL = {'completed', 'cancelled', 'refunded', 'payment_failed'}

class Kiosk:
    def __init__(self, app):
        self.app = app
        self.backend = IntegratedGUIBackend(app)
        self.cart = {}
        self.order = None
        self.recipe_name = None
        self.machine_id = 'M01'
        self.lock = RLock()
        self.uncertain = False
        self.notice = ''

    def catalog(self):
        metadata = {x['ingredient_id']: x for x in self.app.ingredients.get_ingredients()}
        return [dict(asdict(i), category=metadata.get(i.ingredient_id, {}).get('category', 'other'),
                     amount_per_serving=metadata.get(i.ingredient_id, {}).get('amount_per_serving'),
                     base_unit=metadata.get(i.ingredient_id, {}).get('unit')) for i in self.backend.list_ingredients()]

    def recipes(self, catalog):
        by_id = {i['ingredient_id']: i for i in catalog}
        rows = []
        for recipe in self.app.ingredients.recommend_recipe():
            items = {i['ingredient_id']: i['quantity'] for i in recipe['items']}
            available = all(i in by_id and by_id[i]['enabled'] and by_id[i]['available_quantity'] is not None and by_id[i]['available_quantity'] >= n for i,n in items.items())
            rows.append({'id':recipe['drink_id'], 'name':recipe['name'], 'items':items,
                         'available':available, 'price':sum(by_id[i]['unit_price']*n for i,n in items.items() if i in by_id)})
        return sorted(rows, key=lambda x:x['id'])

    def state(self):
        catalog = self.catalog()
        by_id = {i['ingredient_id']: i for i in catalog}
        validation = self.app.ingredients.validate_recipe(items=[{'ingredient_id':i,'quantity':n} for i,n in self.cart.items()])
        return {'ingredients':catalog, 'recipes':self.recipes(catalog), 'cart':dict(self.cart),
                'recipe_name':self.recipe_name, 'order':asdict(self.order) if self.order else None,
                'total':sum(by_id[i]['unit_price']*n for i,n in self.cart.items() if i in by_id),
                'machine_id':self.machine_id, 'sellable':self.backend.machine_sellable(self.machine_id),
                'validation':validation['errors'], 'uncertain':self.uncertain,
                'session_id':self.app.session_id, 'notice':self.notice}

    def editable(self):
        if self.order is not None or self.uncertain:
            raise ValueError('当前订单已锁定；请先结算或取消，再开始新订单。')

    def action(self, action, body):
        with self.lock:
            self.notice = ''
            if action == 'state':
                pass
            elif action == 'change':
                self.editable()
                iid = body.get('ingredient_id')
                delta = body.get('delta')
                if type(delta) is not int or delta not in (-1,1):
                    raise ValueError('份数调整无效')
                item = next((i for i in self.catalog() if i['ingredient_id']==iid), None)
                if not item: raise ValueError('食材不存在')
                n = self.cart.get(iid, 0) + delta
                if delta > 0 and (not item['enabled'] or item['available_quantity'] is None or n > item['available_quantity']):
                    raise ValueError(f"{item['name']}可用库存不足或暂不可售")
                if n > 0: self.cart[iid] = n
                else: self.cart.pop(iid, None)
                self.recipe_name = None
            elif action == 'preset':
                self.editable()
                recipe = next((r for r in self.recipes(self.catalog()) if r['id']==body.get('recipe_id')),None)
                if not recipe or not recipe['available']: raise ValueError('该饮品当前不可选，请查看可用食材')
                self.cart = dict(recipe['items'])
                self.recipe_name = recipe['name']
            elif action == 'clear':
                self.editable()
                self.cart.clear(); self.recipe_name = None
            elif action == 'machine':
                self.editable()
                mid = body.get('machine_id')
                if not isinstance(mid,str) or not self.backend.machine_sellable(mid.strip()): raise ValueError('该设备不可售或不存在')
                self.machine_id = mid.strip()
            elif action == 'create':
                self.editable()
                try:
                    self.order = self.backend.create_order(self.machine_id, dict(self.cart))
                except SalesError:
                    raise
                except Exception:
                    self.uncertain = True
                    raise
                self.notice = '订单已创建，请确认实际应付金额后支付。'
            elif action in ('pay','cancel','query'):
                if not self.order: raise ValueError('尚未创建订单')
                if body.get('order_id') != self.order.order_id: raise ValueError('订单已变更，请刷新页面')
                if action == 'pay' and (self.order.order_status != 'pending_payment' or self.uncertain): raise ValueError('当前状态不可支付，请查询原订单')
                if action == 'cancel' and (self.order.order_status not in {'pending_payment','cancel_pending'} or self.uncertain): raise ValueError('当前状态不可取消，请查询原订单')
                try:
                    call = {'pay':self.backend.pay,'cancel':self.backend.cancel_order,'query':self.backend.get_order_status}[action]
                    self.order = call(self.order.order_id)
                    self.uncertain = False
                except Exception:
                    self.uncertain = True
                    raise
                self.notice = '已读取最新订单与库存。'
            elif action == 'new':
                if self.uncertain or (self.order and self.order.order_status not in TERMINAL): raise ValueError('订单仍待处理，不能创建新订单')
                self.order = None; self.cart.clear(); self.recipe_name = None
            else:
                raise ValueError('未知操作')
            return self.state()


def explain(exc):
    details = [getattr(x,'message',str(x)) for x in getattr(exc,'errors',())]
    details.extend(f'{x.name}缺少{x.amount}{x.unit}' for x in getattr(exc,'shortages',()))
    return '；'.join(dict.fromkeys(details)) or str(exc) or type(exc).__name__


def make_server(kiosk):
    token = uuid4().hex
    prefix = '/' + token + '/'
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args): pass
        def allowed(self):
            return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}' and self.path.startswith(prefix)
        def send_data(self, code, data, mime):
            self.send_response(code)
            self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'")
            self.end_headers(); self.wfile.write(data)
        def json(self, code, value): self.send_data(code,json.dumps(value,ensure_ascii=False).encode('utf-8'),'application/json; charset=utf-8')
        def do_GET(self):
            if not self.allowed(): return self.send_error(404)
            rel = unquote(urlsplit(self.path).path[len(prefix):])
            if rel == 'api/state':
                try: return self.json(200,{'ok':True,'state':kiosk.action('state',{})})
                except Exception as exc: return self.json(500,{'ok':False,'error':explain(exc)})
            if rel in ('','index.html','app.js','style.css'):
                p = HERE/'web'/(rel or 'index.html')
            elif rel.startswith('assets/'):
                p = (HERE/rel).resolve()
                if not p.is_relative_to((HERE/'assets').resolve()): return self.send_error(404)
            else: return self.send_error(404)
            if not p.is_file(): return self.send_error(404)
            mime = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
            self.send_data(200,p.read_bytes(),mime+('; charset=utf-8' if p.suffix in {'.html','.css','.js'} else ''))
        def do_POST(self):
            if not self.allowed(): return self.send_error(404)
            if self.headers.get('Origin') != f'http://127.0.0.1:{self.server.server_port}': return self.send_error(403)
            rel = urlsplit(self.path).path[len(prefix):]
            if not rel.startswith('api/'): return self.send_error(404)
            try:
                n = int(self.headers.get('Content-Length',0))
                if not 0 < n <= 16384: raise ValueError('请求大小无效')
                body = json.loads(self.rfile.read(n))
                if not isinstance(body,dict): raise ValueError('请求格式无效')
                state = kiosk.action(rel[4:],body)
                self.json(200,{'ok':True,'state':state})
            except Exception as exc:
                self.json(400,{'ok':False,'error':explain(exc)})
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads = True
    return server, f'http://127.0.0.1:{server.server_port}{prefix}'


def run(open_browser=True):
    with create_demo_application() as app:
        server, url = make_server(Kiosk(app))
        print('TEA LAB 本地点单服务已启动：'+url,flush=True)
        print('关闭此窗口或按 Ctrl+C 退出本次演示。浏览器刷新不会重置本次订单。',flush=True)
        if open_browser:
            try: webbrowser.open(url,new=1)
            except Exception: pass
        try: server.serve_forever()
        except KeyboardInterrupt: pass
        finally: server.server_close()
