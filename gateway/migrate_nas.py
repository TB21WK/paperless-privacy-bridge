"""One-time, guarded 0.5.2 -> external gateway migration on this NAS.

Private container inspections and backups never leave the NAS. No model request
or document mutation is performed. Run from the staged, tested source directory.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from native.deploy_paperless import Engine
from gateway.deployment import (STOCK_IMAGE, STOCK_REFERENCE, stock_payload,
                                independent_bridge_payload, without_backend_port,
                                compare_stack_configs)

ROOT=Path('/volume1/docker/paperless-ai')
SOURCE=ROOT/'project-v0.5.0'
CANDIDATE=ROOT/'gateway-v0.6.0-candidate'
STACK=Path('/volume1/docker/portainer/compose/1/docker-compose.yml')
ACTIVE=ROOT/'gateway-deployment/active.json'
BRIDGE='paperless-privacy-bridge'
VERSION='0.6.0'


def run(args,*,data=None,timeout=300):
    result=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if result.returncode:raise RuntimeError('local_command_failed')
    return result.stdout


def digest(value):
    return hashlib.sha256(value).hexdigest()


def private_json(path,value):
    path.write_text(json.dumps(value));path.chmod(0o600)


def resolve(file):
    return json.loads(run(['docker','compose','-p','paperlessngx','-f',str(file),'config','--format','json']))


def atomically_write(file,raw):
    mode=file.stat().st_mode & 0o777
    fd,temp=tempfile.mkstemp(prefix='.privacy-gateway-',dir=file.parent)
    try:
        with os.fdopen(fd,'wb') as target:target.write(raw);target.flush();os.fsync(target.fileno())
        os.chmod(temp,mode);os.replace(temp,file)
    finally:
        if os.path.exists(temp):os.unlink(temp)


STATE_SCRIPT=r'''
import hashlib,json,sqlite3
from pathlib import Path
p=Path('/state');db=sqlite3.connect('file:/state/state.sqlite3?mode=ro',uri=True)
tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
result={'tables':{},'files':{}}
# Texts of finished steps and short-lived tokens are removed on purpose. They
# are left out on both sides; every other column is still compared strictly.
done=set()
if 'live_jobs' in tables:done={r[0] for r in db.execute("SELECT id FROM live_jobs WHERE phase IN ('completed','completed_verified')")}
texts={'live_jobs':'text','documents':'masked','pipeline_jobs':'text'}
for name in tables:
 if name in ('native_reviews','native_saves','native_save_policies'):continue
 cursor=db.execute('SELECT * FROM "'+name+'" ORDER BY 1');columns=[c[0] for c in cursor.description];rows=cursor.fetchall()
 if name in texts:
  at=columns.index(texts[name])
  rows=[r[:at]+('',)+r[at+1:] if r[0] in done or (name=='pipeline_jobs' and r[1]=='simulated_done') else r for r in rows]
 if name=='live_jobs' and any(r[1] in ('cloud_in_flight','patch_in_flight','native_save_in_flight') for r in rows):raise SystemExit(2)
 result['tables'][name]={str(r[0]):hashlib.sha256(json.dumps(r,sort_keys=True).encode()).hexdigest() for r in rows}
for name in ('baseline.json','privacy.json'):
 f=p/name
 if f.is_symlink():raise SystemExit(3)
 if f.exists():result['files'][name]=hashlib.sha256(f.read_bytes()).hexdigest()
print(json.dumps(result))
'''


def state_snapshot(name=BRIDGE):
    return json.loads(run(['docker','exec','-i',name,'python','-'],data=STATE_SCRIPT.encode()))


def compare_state(before,after):
    if before['files']!=after['files']:raise RuntimeError('baseline_or_profile_changed')
    for table,rows in before['tables'].items():
        new=after['tables'].get(table,{})
        if table in ('meta','live_meta') and rows!=new:raise RuntimeError('activation_changed')
        if any(new.get(key)!=value for key,value in rows.items()):raise RuntimeError('existing_journal_changed')


def database_snapshot(db):
    def sql(query):
        return run(['docker','exec',db,'sh','-c',
                    'PGPASSWORD="$POSTGRES_PASSWORD" exec psql -X -A -t -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
                    'sh',query]).decode().strip()
    tables=sql("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").splitlines()
    result={}
    for name in tables:
        if not name.replace('_','').isalnum():raise RuntimeError('unsupported_table')
        if not name.startswith(('documents_','guardian_','auth_','paperless_mail_','paperless_application')):continue
        if name in ('documents_log','documents_paperlesstask'):continue
        query='SELECT count(*),md5(COALESCE(string_agg(row_to_json(t)::text,chr(10) ORDER BY row_to_json(t)::text),\'\')) FROM "'+name+'" t'
        result[name]=sql(query)
    if not result.get('documents_document'):raise RuntimeError('document_snapshot_missing')
    return result


def request(url,host=None):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        query=urllib.request.Request(url,headers={'Host':host} if host else {})
        with opener.open(query,timeout=4) as response:return response.status,response.read(2_000_000)
    except urllib.error.HTTPError as error:return error.code,error.read(10000)


def wait_backend(engine,cid):
    # Probe from inside the unpublished container. An unauthenticated root
    # request can redirect to the login page instead of rendering pngx-root;
    # host-to-bridge traffic can also be filtered independently by the NAS.
    probe=r'''
import json,urllib.request,urllib.error
request=urllib.request.Request('http://127.0.0.1:8000/api/documents/?page_size=1',headers={'Accept':'application/json; version=10'})
try:
 with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=3) as response:ready=False
except urllib.error.HTTPError as error:
 ready=error.code in (401,403) and error.headers.get_content_type()=='application/json'
except Exception:ready=False
print(json.dumps({'ready':ready}))
'''
    deadline=time.monotonic()+360
    while time.monotonic()<deadline:
        item=engine.call('GET','/containers/'+cid+'/json')
        if not item['State']['Running']:raise RuntimeError('backend_stopped')
        try:
            result=subprocess.run(['docker','exec',cid,'python','-c',probe],capture_output=True,timeout=8)
            if result.returncode==0 and json.loads(result.stdout).get('ready') is True:return
        except (OSError,ValueError,subprocess.TimeoutExpired):pass
        time.sleep(2)
    raise RuntimeError('backend_not_ready')


def retire(engine,original,name):
    engine.call('POST','/containers/'+original['Id']+'/update',{'RestartPolicy':{'Name':'no','MaximumRetryCount':0}})
    engine.call('POST','/containers/'+original['Id']+'/rename?name='+name)


def copy_source():
    for name in ('bridge.py','pipeline.py','live.py','native_backend.py','Dockerfile','compose.yaml','upgrade-nas.sh'):
        shutil.copy2(CANDIDATE/name,SOURCE/name)
    shutil.copytree(CANDIDATE/'gateway',SOURCE/'gateway',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))


def main():
    os.umask(0o077)
    if Path(__file__).resolve().parents[1]!=CANDIDATE:raise RuntimeError('run_only_staged_source')
    if ACTIVE.exists():raise RuntimeError('gateway_already_recorded')
    engine=Engine()
    originals={name:engine.call('GET','/containers/'+name+'/json') for name in ('PaperlessNGX',BRIDGE)}
    if any(not item['State']['Running'] for item in originals.values()):raise RuntimeError('service_not_running')
    stock=engine.call('GET','/images/'+STOCK_REFERENCE+'/json')
    if stock['Id']!=STOCK_IMAGE:raise RuntimeError('stock_image_changed')
    images={name:engine.call('GET','/images/'+name+':'+VERSION+'/json')['Id'] for name in
            ('paperless-privacy-bridge','paperless-privacy-gateway','paperless-privacy-frontend')}
    payloads={'PaperlessNGX':stock_payload(originals['PaperlessNGX']),
              BRIDGE:independent_bridge_payload(originals[BRIDGE],'paperless-privacy-bridge:'+VERSION)}
    for name in ('privacy-gateway','privacy-frontend'):
        found=engine.call('GET','/containers/json?all=1&filters='+__import__('urllib.parse').parse.quote(json.dumps({'name':['^/'+name+'$']})))
        if found:raise RuntimeError('sidecar_name_in_use')
    old=STACK.read_bytes();new=without_backend_port(old.decode()).encode()
    before=resolve(STACK)
    fd,temp=tempfile.mkstemp(prefix='.privacy-gateway-check-',suffix='.yml',dir=STACK.parent)
    try:
        with os.fdopen(fd,'wb') as target:target.write(new)
        compare_stack_configs(before,resolve(Path(temp)))
    finally:os.unlink(temp)
    if before['services']['paperless']['image']!='paperlessngx/paperless-ngx:latest':raise RuntimeError('stack_image_changed')
    db=before['services']['db']['container_name']
    db_info=engine.call('GET','/containers/'+db+'/json')
    if db_info['Config']['Image']!='postgres:16' or not db_info['State']['Running']:raise RuntimeError('unexpected_database')
    state_snapshot() # Refuse a live/uncertain network operation before downtime.
    if sys.argv[1:]==['--check']:
        print('migration_preflight_ok; no_services_changed',flush=True)
        return
    if sys.argv[1:]:raise RuntimeError('unexpected_argument')
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=ROOT/'gateway-deploy-backups'/stamp;backup.mkdir(parents=True,mode=0o700)
    private_json(backup/'original-containers.json',originals)
    (backup/'portainer-stack.yml').write_bytes(old)
    (backup/'source-before').mkdir(mode=0o700)
    for name in ('bridge.py','pipeline.py','live.py','native_backend.py','Dockerfile','compose.yaml','upgrade-nas.sh'):
        shutil.copy2(SOURCE/name,backup/'source-before'/name)
    retired={name:name+'-before-gateway-'+stamp for name in originals}
    record={'version':VERSION,'backup_directory':str(backup),'old_ids':{n:v['Id'] for n,v in originals.items()},
            'retired_names':retired,'new_ids':{},'stock_image':STOCK_IMAGE,'images':images,
            'stack_before_sha256':digest(old),'stack_after_sha256':digest(new),'active':False}
    private_json(backup/'migration.json',record)
    stopped=[];renamed=[];created={};source_changed=False;stack_changed=False
    compose=['docker','compose','-p','project','-f',str(SOURCE/'compose.yaml'),'-f',str(SOURCE/'gateway/compose.gateway.yaml')]
    try:
        print('migration_preflight_ok; stopping_for_consistent_backup',flush=True)
        for name in ('PaperlessNGX',BRIDGE):
            engine.call('POST','/containers/'+originals[name]['Id']+'/stop?t=60');stopped.append(name)
        # State is read through a root helper while the service is stopped.
        frozen=json.loads(run(['docker','run','--rm','-i','--network','none','--user','0:0','--cap-drop','ALL',
            '--cap-add','DAC_OVERRIDE','--read-only','--mount','type=bind,src='+str(ROOT/'state')+',dst=/state,readonly',
            '--entrypoint','python','paperless-privacy-bridge:'+VERSION,'-'],data=STATE_SCRIPT.encode()))
        private_json(backup/'state-before.json',frozen)
        db_before=database_snapshot(db);private_json(backup/'database-before.json',db_before)
        dump=backup/'database.pgdump'
        with dump.open('wb') as target:
            result=subprocess.run(['docker','exec',db,'sh','-c',
                'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'],
                stdout=target,stderr=subprocess.PIPE,timeout=600)
        with dump.open('rb') as target:signature=target.read(5)
        if result.returncode or signature!=b'PGDMP':raise RuntimeError('database_backup_failed')
        with dump.open('rb') as target:
            check=subprocess.run(['docker','exec','-i',db,'pg_restore','--list'],stdin=target,
                                 stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=300)
        if check.returncode:raise RuntimeError('database_backup_verification_failed')
        helper=(Path(__file__).parent/'backup_files.py').read_bytes()
        mounts=[]
        for name in ('data','media','export','consume','trash'):
            mounts+=['--mount','type=bind,src=/volume1/docker/paperlessngx/'+name+',dst=/sources/paperless/'+name+',readonly']
        for name,path in (('state',ROOT/'state'),('config',ROOT/'config'),('secrets',ROOT/'secrets'),('source',SOURCE)):
            mounts+=['--mount','type=bind,src='+str(path)+',dst=/sources/bridge/'+name+',readonly']
        run(['docker','run','--rm','-i','--network','none','--user','0:0','--cap-drop','ALL','--cap-add','DAC_OVERRIDE',
             '--cap-add','CHOWN','--cap-add','FOWNER',
             '--read-only',*mounts,'--mount','type=bind,src='+str(backup)+',dst=/backup','--entrypoint','python',
             'paperless-privacy-bridge:'+VERSION,'-'],data=helper,timeout=1800)
        print('private_database_files_and_journal_backups_ok',flush=True)
        for name in ('PaperlessNGX',BRIDGE):
            retire(engine,originals[name],retired[name]);renamed.append(name)
            created[name]=engine.call('POST','/containers/create?name='+name,payloads[name])['Id']
            engine.call('POST','/containers/'+created[name]+'/start')
            if name=='PaperlessNGX':wait_backend(engine,created[name])
        record['new_ids']=created;private_json(backup/'migration.json',record)
        deadline=time.monotonic()+60
        while True:
            try:
                if request('http://127.0.0.1:8788/live')[0]==401:break
            except (OSError,TimeoutError):pass
            if time.monotonic()>deadline:raise RuntimeError('bridge_not_ready')
            time.sleep(1)
        compare_state(frozen,state_snapshot())
        if database_snapshot(db)!=db_before:raise RuntimeError('paperless_metadata_changed')
        copy_source();source_changed=True
        if STACK.read_bytes()!=old:raise RuntimeError('stack_changed_concurrently')
        atomically_write(STACK,new);stack_changed=True
        run(compose+['up','-d','--no-deps','--no-build','privacy-gateway','privacy-frontend'])
        deadline=time.monotonic()+45
        while True:
            try:
                status,body=request('http://127.0.0.1:8777/')
                health=request('http://127.0.0.1:8777/privacy-health')
                if status==200 and body.count(b'/privacy-bridge/native.js')==1 and health[0]==200:break
            except (OSError,TimeoutError):pass
            if time.monotonic()>deadline:raise RuntimeError('frontend_not_ready')
            time.sleep(1)
        if request('http://127.0.0.1:8777/api/documents/709/privacy_review/')[0]!=401:raise RuntimeError('authentication_failed')
        if request('http://127.0.0.1:8777/api/documents/709/ai_suggestions/')[0]!=401:raise RuntimeError('suggestion_guard_failed')
        if request('http://127.0.0.1:8777/privacy-bridge/native.js')[0]!=200:raise RuntimeError('asset_missing')
        backend=engine.call('GET','/containers/PaperlessNGX/json')
        if backend['Image']!=STOCK_IMAGE or backend['HostConfig'].get('PortBindings'):raise RuntimeError('backend_publication_remaining')
        if any(m['Destination']=='/run/secrets/privacy_bridge_token' for m in backend['Mounts']):raise RuntimeError('stock_has_pairing_secret')
        current_bridge=engine.call('GET','/containers/'+BRIDGE+'/json')
        if current_bridge['Config']['Env']!=originals[BRIDGE]['Config']['Env']:raise RuntimeError('bridge_activation_changed')
        if current_bridge['HostConfig']['Binds']!=originals[BRIDGE]['HostConfig']['Binds']:raise RuntimeError('bridge_mounts_changed')
        compare_state(frozen,state_snapshot())
        if database_snapshot(db)!=db_before:raise RuntimeError('post_deploy_metadata_changed')
        for name in ('privacy-gateway','privacy-frontend'):
            item=engine.call('GET','/containers/'+name+'/json')
            if not item['State']['Running'] or not item['HostConfig']['ReadonlyRootfs'] or item['HostConfig']['CapDrop']!=['ALL']:raise RuntimeError('sidecar_privilege_check_failed')
            if item['Config']['Labels'].get('com.docker.compose.project')=='paperlessngx':raise RuntimeError('sidecar_in_backend_stack')
        record['active']=True;ACTIVE.parent.mkdir(mode=0o700,exist_ok=True)
        private_json(ACTIVE,record);private_json(backup/'migration.json',record)
        print(json.dumps({'gateway_installed':True,'version':VERSION,'host_port':8777,'backend_unmodified':True,
            'existing_journal_preserved':True,'document_metadata_preserved':True,'new_cloud_calls':0,
            'backup_directory':str(backup)}),flush=True)
    except Exception as failure:
        print('migration_failed; restoring_previous_containers',flush=True)
        import re
        record['failure_category']=str(failure) if re.fullmatch('[a-z_0-9]{1,90}',str(failure)) else type(failure).__name__
        rollback_ok=True
        try:
            # Remove only this new, independently named pair, never a stack-wide down.
            for name in ('privacy-frontend','privacy-gateway'):
                try:engine.call('DELETE','/containers/'+name+'?force=1')
                except Exception:pass
            for name,cid in reversed(list(created.items())):
                engine.call('DELETE','/containers/'+cid+'?force=1')
            if stack_changed:
                if STACK.read_bytes()!=new:raise RuntimeError('stack_rollback_concurrent_change')
                atomically_write(STACK,old)
            if source_changed:
                for file in (backup/'source-before').iterdir():shutil.copy2(file,SOURCE/file.name)
            for name in reversed(renamed):engine.call('POST','/containers/'+originals[name]['Id']+'/rename?name='+name)
            for name in stopped:
                engine.call('POST','/containers/'+originals[name]['Id']+'/update',{'RestartPolicy':originals[name]['HostConfig']['RestartPolicy']})
                engine.call('POST','/containers/'+originals[name]['Id']+'/start')
        except Exception:rollback_ok=False
        record['rollback_containers_restored']=rollback_ok
        record['source_files_updated']=source_changed
        private_json(backup/'migration.json',record)
        raise RuntimeError('migration_failed_previous_restored' if rollback_ok else 'migration_failed_check_private_record') from None


if __name__=='__main__':
    try:main()
    except Exception as error:
        # Never render raw subprocess stderr, environment, DB rows or HTTP bodies.
        print(json.dumps({'migration_succeeded':False,'category':str(error) if type(error) is RuntimeError else 'preflight_or_local_operation_failed'}))
        raise SystemExit(1)
