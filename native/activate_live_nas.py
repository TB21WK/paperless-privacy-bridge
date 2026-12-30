"""Explicitly approved activation. Runs on NAS; never prints secrets or OCR."""
import datetime as dt
import json,os,subprocess,time,uuid
import sys
from pathlib import Path
ROOT=Path('/volume1/docker/paperless-ai')
PROJECT=ROOT/'project-v0.5.0'
LIVE=ROOT/'live-activation'
def run(args,source=None):
    value=subprocess.run(args,input=source,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    if value.returncode:raise RuntimeError('local_step_failed')
    return value.stdout

BACKUP='''import datetime as dt,json,os,shutil,sqlite3
from pathlib import Path
os.umask(0o077)
folder=Path('/state/backups')/('before-live-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
folder.mkdir(parents=True)
src=sqlite3.connect('file:/state/state.sqlite3?mode=ro',uri=True);dst=sqlite3.connect(folder/'state.sqlite3');src.backup(dst);dst.close();src.close()
for name in ('privacy.json','baseline.json'):
 p=Path('/state',name)
 if p.is_symlink():raise SystemExit(1)
 if p.exists():shutil.copyfile(p,folder/name)
print(json.dumps({'backup':str(folder)}))
'''
VERIFY='''import base64,datetime as dt,json,os,sqlite3,urllib.request,urllib.error
from pathlib import Path
from bridge import load_profile,profile_complete
assert os.getenv('CLOUD_ENABLED')=='true' and os.getenv('PAPERLESS_WRITE_ENABLED')=='true' and os.getenv('NATIVE_ADAPTER_ENABLED')=='true'
assert profile_complete(load_profile())
assert Path('/run/secrets/anthropic_api_key').stat().st_size>24
db=sqlite3.connect('file:/state/state.sqlite3?mode=ro',uri=True)
previous=sqlite3.connect('file:'+os.getenv('ACTIVATION_BACKUP')+'/state.sqlite3?mode=ro',uri=True)
assert dict(db.execute('SELECT key,value FROM meta'))['sha256']=='a834cff1af5b3f95b1e4571894b70e887c15643068c48c025b93d88498e3bc0a'
for table in ('documents','pipeline_meta','pipeline_jobs'):
 assert list(db.execute('SELECT * FROM '+table+' ORDER BY 1'))==list(previous.execute('SELECT * FROM '+table+' ORDER BY 1'))
assert Path('/state/privacy.json').read_bytes()==Path(os.getenv('ACTIVATION_BACKUP'),'privacy.json').read_bytes()
meta=dict(db.execute('SELECT key,value FROM live_meta'))
assert meta['activation']==os.getenv('LIVE_ACTIVATION_ID') and meta['origin']=='http://PaperlessNGX:8000'
assert int(meta['max_id'])>=708 and 703 in json.loads(meta['excluded_ids'])
for table in ('live_jobs','live_events','live_native_owners','native_reviews','native_saves'):assert db.execute('SELECT count(*) FROM '+table).fetchone()[0]==0
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:opener.open('http://127.0.0.1:8080/live',timeout=5);raise AssertionError('authentication_missing')
except urllib.error.HTTPError as error:assert error.code==401
password=Path('/run/secrets/ui_password').read_text().strip()
req=urllib.request.Request('http://127.0.0.1:8080/live',headers={'Authorization':'Basic '+base64.b64encode(('review:'+password).encode()).decode()})
with opener.open(req,timeout=10) as response:page=response.read().decode();assert response.status==200
assert 'freigeschaltet, nur nach Einzelfreigabe' in page and 'freigeschaltet, nur nach zweiter Freigabe' in page
print(json.dumps({'active':True,'cutoff':meta['cutoff'],'maximum_excluded_id':int(meta['max_id']),'excluded_visible_count':len(json.loads(meta['excluded_ids'])),'baseline_preserved':True,'profile_preserved':True,'prior_journals_preserved':True,'cloud_calls':0,'ki_writes':0}))
'''

def main():
    os.umask(0o077)
    sys.path.insert(0,str(PROJECT/'native'))
    from deploy_paperless import Engine,IMAGE,VERSION
    native=Engine().call('GET','/containers/PaperlessNGX/json')
    target=Engine().call('GET','/images/'+IMAGE+'/json')
    if native['Image']!=target['Id'] or (native['Config'].get('Labels') or {}).get('privacy-bridge.native.version')!=VERSION or native['State'].get('Health',{}).get('Status')!='healthy':
        raise RuntimeError('native_extension_not_verified')
    LIVE.mkdir(mode=0o700,exist_ok=True)
    record=LIVE/'activation.json'
    if record.exists():
        state=json.loads(record.read_text());uuid.UUID(state['activation'])
        if state.get('active'):raise RuntimeError('already_active_verify_existing_state')
    else:
        state={'activation':str(uuid.uuid4()),'approved_at':dt.datetime.now(dt.timezone.utc).isoformat(),'active':False}
        fd=os.open(record,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w') as stream:json.dump(state,stream);stream.flush();os.fsync(stream.fileno())
    override=LIVE/'compose.live.json'
    override.write_text(json.dumps({'services':{'privacy-bridge':{'environment':{'CLOUD_ENABLED':'true','PAPERLESS_WRITE_ENABLED':'true','LIVE_ACTIVATION_ID':state['activation']},'secrets':['paperless_api_token','ui_password','native_bridge_token','anthropic_api_key']}},'secrets':{'anthropic_api_key':{'file':str(ROOT/'secrets/anthropic_api_key')}}},indent=2))
    override.chmod(0o600)
    base=['docker','compose','-p','project','-f',str(PROJECT/'compose.yaml')]
    live=base+['-f',str(override)]
    run(live+['config','-q'])
    backup=json.loads(run(['docker','exec','-i','paperless-privacy-bridge','python'],BACKUP))['backup']
    state['backup']=backup;record.write_text(json.dumps(state,indent=2))
    started=False
    try:
        started=True;run(live+['up','-d','--no-build'])
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            try:
                report=json.loads(run(['docker','exec','-i','-e','ACTIVATION_BACKUP='+backup,'paperless-privacy-bridge','python'],VERIFY))
                state.update(report);state.pop('paused_reason',None);record.write_text(json.dumps(state,indent=2));record.chmod(0o600)
                print(json.dumps(report));return
            except Exception:time.sleep(2)
        raise RuntimeError('activation_not_verified')
    except Exception:
        if started:
            run(base+['up','-d','--no-build'])
        raise RuntimeError('activation_failed_dry_run_restored') from None

if __name__=='__main__':
    try:
        if sys.argv[1:]!=['--activate-approved-live']:raise RuntimeError('activation_approval_flag_required')
        main()
    except Exception as error:
        category=str(error) if str(error) in ('activation_approval_flag_required','native_extension_not_verified','already_active_verify_existing_state','activation_failed_dry_run_restored') else 'activation_stopped_check_nas_status'
        print(category);raise SystemExit(1)
