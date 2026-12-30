"""One approved, fixed synthetic format test. No Paperless/profile inputs."""
import argparse,fcntl,hashlib,json,os,sqlite3
from pathlib import Path
from pipeline import structured_message_request
from live import Client,Policy,safe_failure

TEXT='SYNTHETIC FORMAT TEST. All data invented. Invoice date: 2026-11-08. Service: JSON format validation. Total: 25.00 EUR. This is not a real invoice.'
REQUEST=structured_message_request(TEXT,'claude-haiku-5-5')
BODY=json.dumps(REQUEST,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
SHA=hashlib.sha256(BODY).hexdigest()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('operation',choices=['prepare','send','status']);parser.add_argument('--approve');args=parser.parse_args()
    os.umask(0o077)
    root=Path('/canary-state');root.mkdir(exist_ok=True)
    lock=(root/'canary.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    db=sqlite3.connect(root/'canary.sqlite3');db.execute('PRAGMA synchronous=FULL')
    db.execute("CREATE TABLE IF NOT EXISTS attempt(id INTEGER PRIMARY KEY CHECK(id=1),sha TEXT NOT NULL,phase TEXT NOT NULL,error TEXT NOT NULL DEFAULT '',proposal TEXT NOT NULL DEFAULT '{}',shape TEXT NOT NULL DEFAULT '{}')")
    if args.operation=='prepare':
        with db:db.execute("INSERT OR IGNORE INTO attempt(id,sha,phase) VALUES (1,?,'prepared')",(SHA,))
        (root/'request.json').write_bytes(BODY)
    row=db.execute('SELECT sha,phase,error,shape FROM attempt WHERE id=1').fetchone()
    if not row or row[0]!=SHA:raise RuntimeError('canary_state_or_request_mismatch')
    if args.operation=='send':
        if args.approve!=SHA or row[1]!='prepared':raise RuntimeError('approval_required_or_already_attempted')
        shape={}
        class ObservedClient(Client):
            def _request(self,*a,**kw):
                value=super()._request(*a,**kw)
                if isinstance(value,dict):
                    reason=value.get('stop_reason');shape['stop_reason']=reason if reason in ('end_turn','max_tokens','refusal','tool_use') else 'other'
                    blocks=value.get('content');shape['content_types']=[b.get('type') if b.get('type') in ('text','thinking','redacted_thinking','tool_use') else 'other' for b in blocks if isinstance(b,dict)] if isinstance(blocks,list) else []
                return value
        with db:db.execute("UPDATE attempt SET phase='in_flight' WHERE id=1")
        try:
            value=ObservedClient(None,Policy(True,False,'8e73a986-5abd-435f-8b27-b02450fac4cf')).cloud(TEXT)
            with db:db.execute("UPDATE attempt SET phase='completed',proposal=?,shape=? WHERE id=1",(json.dumps(value,ensure_ascii=False),json.dumps(shape)))
        except Exception as error:
            with db:db.execute("UPDATE attempt SET phase='uncertain',error=?,shape=? WHERE id=1",(safe_failure(error),json.dumps(shape)))
        row=db.execute('SELECT sha,phase,error,shape FROM attempt WHERE id=1').fetchone()
    print(json.dumps({'request_sha':row[0],'phase':row[1],'error_category':row[2],'shape':json.loads(row[3]),'paperless_access':False,'private_profile_access':False}))
    if args.operation=='send' and row[1]!='completed':raise SystemExit(1)

if __name__=='__main__':
    try:main()
    except SystemExit:raise
    except Exception:
        print('structured_canary_stopped; no_contents_or_secrets_output');raise SystemExit(1)
