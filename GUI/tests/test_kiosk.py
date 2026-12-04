import json
import unittest
from threading import Thread
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from beverage_backend.application import create_demo_application
from GUI.local_app import Kiosk, make_server

class KioskTest(unittest.TestCase):
    def setUp(self):
        self.app = create_demo_application()
        self.addCleanup(self.app.close)
        self.k = Kiosk(self.app)

    def test_presets_and_real_price(self):
        s = self.k.action('state', {})
        self.assertEqual(len(s['recipes']), 6)
        self.assertEqual(len(s['ingredients']), 5)
        s = self.k.action('preset', {'recipe_id':'D002'})
        self.assertEqual(s['cart'], {'I001':1,'I003':2,'I004':2})
        self.assertEqual(s['total'], 500)
        self.assertEqual(s['validation'], [])

    def test_three_orders_and_stock(self):
        for n in range(3):
            self.k.action('change', {'ingredient_id':'I001','delta':1})
            s=self.k.action('create',{})
            oid=s['order']['order_id']
            self.assertEqual(s['ingredients'][0]['available_quantity'],10-n)
            with self.assertRaises(ValueError): self.k.action('change',{'ingredient_id':'I001','delta':1})
            self.assertEqual(self.k.action('state',{})['order']['order_id'],oid)
            s=self.k.action('pay',{'order_id':oid})
            self.assertEqual(s['order']['order_status'],'completed')
            self.assertEqual(s['ingredients'][0]['available_quantity'],9-n)
            self.k.action('new',{})

    def test_invalid_base_cancel_and_refund(self):
        s=self.k.action('change',{'ingredient_id':'I004','delta':1})
        self.assertIn('MISSING_BASE',[e['code'] for e in s['validation']])
        with self.assertRaises(Exception): self.k.action('create',{})
        self.k.action('clear',{})
        self.k.action('preset',{'recipe_id':'D001'})
        s=self.k.action('create',{})
        s=self.k.action('cancel',{'order_id':s['order']['order_id']})
        self.assertEqual(s['order']['order_status'],'cancelled')
        self.assertEqual(s['ingredients'][0]['available_quantity'],10)
        self.k.action('new',{})
        self.k.action('preset',{'recipe_id':'D001'})
        oid=self.k.action('create',{})['order']['order_id']
        self.app.raw_machine.plan_dispense(oid,'PARTIAL')
        s=self.k.action('pay',{'order_id':oid})
        self.assertEqual(s['order']['order_status'],'refunded')
        self.assertEqual(s['order']['payment_status'],'refunded')

    def test_http_assets_and_state(self):
        server,url=make_server(self.k)
        worker=Thread(target=server.serve_forever,daemon=True); worker.start()
        try:
            origin=f'http://127.0.0.1:{server.server_port}'
            for file in ('','style.css','app.js','assets/hero_editorial.jpg','assets/hero_pour.webp'):
                with urlopen(url+file,timeout=5) as r: self.assertEqual(r.status,200); self.assertTrue(r.read())
            with urlopen(url+'assets/hero_pour.webp',timeout=5) as r:
                self.assertEqual(r.headers.get_content_type(),'image/webp')
            def call(action, data):
                req=Request(url+'api/'+action,data=json.dumps(data).encode(),headers={'Origin':origin,'Content-Type':'application/json'})
                with urlopen(req,timeout=5) as r: return json.load(r)['state']
            s=call('preset',{'recipe_id':'D002'})
            self.assertEqual(s['total'],500)
            s=call('create',{}); oid=s['order']['order_id']
            with urlopen(url+'api/state',timeout=5) as r: self.assertEqual(json.load(r)['state']['order']['order_id'],oid)
            s=call('pay',{'order_id':oid}); self.assertEqual(s['order']['order_status'],'completed')
            with self.assertRaises(HTTPError): urlopen(Request(url+'api/new',data=b'{}',headers={'Origin':'http://example.com'}),timeout=5)
        finally:
            server.shutdown();server.server_close();worker.join()

if __name__=='__main__': unittest.main()
