"""Internal calls must pass a restricted PAPERLESS_ALLOWED_HOSTS."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler,HTTPServer
from unittest.mock import patch

import bridge as b
import live
from gateway.adapter import Gateway,Reply


class InternalHostTests(unittest.TestCase):
    def setUp(self):
        self.seen=seen=[]
        class Paperless(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def answer(self):
                seen.append((self.command,self.path.partition('?')[0],self.headers.get_all('Host'),self.headers['Authorization']))
                self.rfile.read(int(self.headers.get('Content-Length','0')))
                raw=json.dumps({'count':0,'results':[],'next':None}).encode()
                self.send_response(200 if self.headers['Host']=='localhost' else 400)
                self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            do_GET=do_PATCH=answer
        self.server=HTTPServer(('127.0.0.1',0),Paperless)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):self.server.shutdown();self.server.server_close()

    def test_bridge_reads_and_writes_use_the_always_accepted_name(self):
        with patch.dict(b.os.environ,{'PAPERLESS_URL':self.base}),patch.object(b.Path,'read_text',return_value='synthetic'):
            api=b.Paperless();self.assertEqual(api.new_documents(1),[])
            with self.assertRaises(b.FirstPageError):api.first_page_text(5)
            policy=live.Policy(True,True,'06f3a7a1-a46d-4fa5-8a67-845ea4196bad')
            live.Client(api,policy).patch(5,{'title':'Synthetic'})
        self.assertEqual([s[1] for s in self.seen],['/api/documents/','/api/documents/5/download/','/api/documents/5/'])
        for call in self.seen:self.assertEqual(call[2:],(['localhost'],'Token synthetic'))

    def test_gateway_uses_it_only_for_the_technical_user(self):
        calls=[]
        class Transport:
            def request(self,target,method,path,headers,body=None):
                calls.append((path,headers));return Reply.json({'count':0,'results':[],'user':{},'permissions':[],'settings':{}})
        gateway=Gateway(Transport(),public_origins=['http://privacy.test'],technical_key=lambda:'k',bridge_key=lambda:'k')
        self.assertEqual(gateway.handle('GET','/healthz',{'Host':'privacy.test'}).status,200)
        self.assertEqual(calls[0][1]['Host'],'localhost')
        try:gateway.account({'host':'privacy.test','cookie':'x=y'})
        except Exception:pass
        self.assertEqual(calls[1][1]['Host'],'privacy.test')


if __name__=='__main__':unittest.main()
