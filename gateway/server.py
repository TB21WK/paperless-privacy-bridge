"""Small JSON adapter behind nginx. Does not proxy uploads or WebSockets."""
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gateway.adapter import Denied, Gateway, Reply


PDFJS='/privacy-bridge/pdfjs-6.5.438/'
ASSETS={'/privacy-bridge/native.js':('native.js','text/javascript'),
        '/privacy-bridge/native.css':('native.css','text/css'),
        '/privacy-bridge/original.mjs':('original.mjs','text/javascript'),
        **{PDFJS+name:('pdfjs/'+name,'text/javascript' if name.endswith('.mjs') else 'application/wasm')
           for name in ('pdf.min.mjs','pdf.worker.min.mjs','jbig2.wasm','openjpeg.wasm','qcms_bg.wasm')}}


def handler_for(gateway):
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'

        def log_message(self,*args):
            pass

        def send_reply(self,reply):
            self.send_response(reply.status)
            for key,value in reply.headers:
                if key.lower() in {'content-type','set-cookie','cache-control','x-privacy-save-status','x-api-version','x-version','vary'}:
                    self.send_header(key,value)
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Length',str(len(reply.body)))
            self.end_headers()
            if self.command!='HEAD':self.wfile.write(reply.body)

        def execute(self):
            try:
                for key in ('Host','Content-Length','Authorization','Cookie','X-CSRFToken'):
                    if len(self.headers.get_all(key,[]))>1:
                        raise Denied(400,'duplicate_header','Mehrdeutige Anfrage abgewiesen.')
                if self.headers.get('Transfer-Encoding'):
                    raise Denied(400,'transfer_encoding','Nicht unterstützte Anfrageübertragung.')
                length=self.headers.get('Content-Length','0')
                if not re.fullmatch(r'[0-9]{1,10}',length) or int(length)>2_000_000:
                    raise Denied(413,'body_size','Anfrage zu groß.')
                raw=self.rfile.read(int(length))
                if len(raw)!=int(length):
                    raise Denied(400,'incomplete_body','Unvollständige Anfrage.')
                asset=ASSETS.get(self.path)
                if asset and self.command=='GET':
                    path=Path(__file__).parent/'assets'/asset[0]
                    # Only the versioned library never changes under its path.
                    cache='public, max-age=31536000, immutable' if self.path.startswith(PDFJS) else 'no-store'
                    reply=Reply(200,path.read_bytes(),[('Content-Type',asset[1]),('Cache-Control',cache)])
                else:
                    if self.command in ('POST','PATCH','PUT') and self.headers.get('Content-Type','').split(';',1)[0].strip().lower()!='application/json':
                        raise Denied(415,'content_type','JSON-Anfrage erforderlich.')
                    reply=gateway.handle(self.command,self.path,dict(self.headers),raw)
            except Denied as error:
                self.close_connection=True
                reply=Reply.json({'privacy':[error.message],'privacy_stage':error.code},error.status)
            except Exception:
                self.close_connection=True
                # Never expose request bodies, tokens, upstream responses or
                # exception text through either a response or application logs.
                reply=Reply.json({'privacy':['Die lokale KI-Anbindung ist nicht kompatibel oder nicht erreichbar. Keine automatische Wiederholung.']},503)
            self.send_reply(reply)

        do_GET=do_POST=do_PATCH=do_PUT=do_DELETE=do_OPTIONS=do_HEAD=execute
    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads=True

    def handle_error(self,request,client_address):
        # BaseServer otherwise logs exception stacks including request details.
        pass


def main():
    origins=os.environ.get('PUBLIC_ORIGINS','').split(',')
    gateway=Gateway(public_origins=[o.strip() for o in origins if o.strip()])
    server=Server(('0.0.0.0',8080),handler_for(gateway))
    print('privacy_api_gateway_ready',flush=True)
    server.serve_forever()


if __name__=='__main__':main()
