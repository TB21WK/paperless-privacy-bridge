"""Upgrade only the independent extension, preserving live flags and NAS state.

Run from an explicitly staged directory with three prebuilt 0.13.1 images.
The unmodified Paperless backend and its Portainer stack are never recreated.
"""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from native.deploy_paperless import Engine
from gateway.deployment import clone
from gateway.migrate_nas import STATE_SCRIPT, compare_state, request

ROOT=Path('/volume1/docker/paperless-ai')
SOURCE=ROOT/'project-v0.5.0'
STAGE=ROOT/'extension-v0.13.1-candidate'
NAMES=('paperless-privacy-bridge','privacy-gateway','privacy-frontend')
IMAGES=dict(zip(NAMES,('paperless-privacy-bridge:0.13.1','paperless-privacy-gateway:0.13.1','paperless-privacy-frontend:0.13.1')))


def run(args,data=None,timeout=120):
    p=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if p.returncode:raise RuntimeError('local_command_failed')
    return p.stdout


def private(file,value):
    file.write_text(json.dumps(value));file.chmod(0o600)


def snapshot(name='paperless-privacy-bridge'):
    return json.loads(run(['docker','exec','-i',name,'python','-'],STATE_SCRIPT.encode()))


def root_snapshot():
    return json.loads(run(['docker','run','--rm','-i','--network','none','--user','0:0','--cap-drop','ALL','--cap-add','DAC_OVERRIDE','--read-only',
        '--mount','type=bind,src='+str(ROOT/'state')+',dst=/state,readonly','--entrypoint','python',IMAGES[NAMES[0]],'-'],STATE_SCRIPT.encode()))


def main():
    os.umask(0o077)
    if Path(__file__).resolve().parents[1]!=STAGE:raise RuntimeError('run_only_staged_source')
    arguments=sys.argv[1:]
    if arguments not in ([],['--check'],['--from-0.13.1'],['--from-0.13.1','--check']):raise RuntimeError('unexpected_argument')
    accepted=('0.13.1',) if '--from-0.13.1' in arguments else ('0.13.0',)
    engine=Engine()
    originals={n:engine.call('GET','/containers/'+n+'/json') for n in NAMES}
    previous=originals[NAMES[0]]['Config']['Image'].rsplit(':',1)[-1]
    if previous not in accepted:raise RuntimeError('unexpected_extension_version')
    for name,item in originals.items():
        if item['Config']['Image']!=name.replace('privacy-gateway','paperless-privacy-gateway').replace('privacy-frontend','paperless-privacy-frontend')+':'+previous:
            raise RuntimeError('unexpected_extension_version')
        if not item['State']['Running'] or not item['HostConfig']['ReadonlyRootfs'] or item['HostConfig']['CapDrop']!=['ALL']:
            raise RuntimeError('unexpected_extension_state')
    for image in IMAGES.values():engine.call('GET','/images/'+image+'/json')
    backend=engine.call('GET','/containers/PaperlessNGX/json')
    if backend['HostConfig'].get('PortBindings'):raise RuntimeError('backend_publication_requires_review')
    snapshot() # No cloud/PATCH/save operation may be interrupted.
    if '--check' in arguments:
        print('extension_upgrade_preflight_ok; no_changes');return
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=ROOT/'extension-deploy-backups'/stamp;backup.mkdir(parents=True,mode=0o700)
    private(backup/'original-containers.json',originals)
    shutil.copytree(SOURCE,backup/'source',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    record={'version':'0.13.1','backup_directory':str(backup),'backend_id':backend['Id'],'old_ids':{n:x['Id'] for n,x in originals.items()},'new_ids':{},'active':False}
    private(backup/'upgrade.json',record)
    created={};stopped=[];renamed=[];source_changed=False
    try:
        print('extension_preflight_ok; stopping_only_extension',flush=True)
        for name in reversed(NAMES):
            cid=originals[name]['Id']
            engine.call('POST','/containers/'+cid+'/update',{'RestartPolicy':{'Name':'no','MaximumRetryCount':0}})
            if name!='privacy-frontend':engine.call('POST','/containers/'+cid+'/kill?signal=SIGINT',expected=(204,409))
            engine.call('POST','/containers/'+cid+'/stop?t=10');stopped.append(name)
            if name=='privacy-frontend':
                deadline=time.monotonic()+75
                while True:
                    try:snapshot();break
                    except RuntimeError:
                        if time.monotonic()>deadline:raise RuntimeError('existing_operation_did_not_finish')
                        time.sleep(1)
        before=root_snapshot();private(backup/'state-before.json',before)
        helper=b"import subprocess; r=subprocess.run(['cp','-a','--reflink=auto','--','/state','/backup/state'],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE); raise SystemExit(r.returncode)"
        run(['docker','run','--rm','-i','--network','none','--user','0:0','--cap-drop','ALL','--cap-add','DAC_OVERRIDE','--cap-add','FOWNER','--cap-add','CHOWN','--read-only',
            '--mount','type=bind,src='+str(ROOT/'state')+',dst=/state,readonly','--mount','type=bind,src='+str(backup)+',dst=/backup','--entrypoint','python',IMAGES[NAMES[0]],'-'],helper,timeout=300)
        print('private_state_and_source_backups_ok',flush=True)
        for name in NAMES:
            old=originals[name]
            engine.call('POST','/containers/'+old['Id']+'/rename?name='+name+'-before-0.13.1-'+stamp);renamed.append(name)
            payload=clone(old,IMAGES[name]);payload['Labels']={**payload.get('Labels',{}),'privacy-bridge.extension.version':'0.13.1'}
            created[name]=engine.call('POST','/containers/create?name='+name,payload)['Id']
            engine.call('POST','/containers/'+created[name]+'/start')
        deadline=time.monotonic()+90
        while True:
            try:
                if request('http://127.0.0.1:8777/privacy-health')[0]==200 and request('http://127.0.0.1:8788/live')[0]==401:break
            except Exception:pass
            if time.monotonic()>deadline:raise RuntimeError('extension_not_ready')
            time.sleep(1)
        status,body=request('http://127.0.0.1:8777/privacy-bridge/native.js')
        if status!=200 or b'privacy_exclusion' not in body or b'privacy-bridge-remember' not in body or b'privacy-bridge-save-dialog' in body or b'Seite 1' not in body or b"checked.type = 'checkbox'" in body or b'Korrespondenten-Vorschlag' in body or b'X-Privacy-Manual-After-AI' not in body or b'privacy-bridge-mask' not in body or b'privacy-bridge-sidebar' not in body or b'privacy-bridge-restart' not in body or b'privacy-bridge-mask-hints' not in body or b'privacy-bridge-legend' not in body or b'privacyBridgePaperlessAi' not in body or b'privacy-bridge-page' not in body:raise RuntimeError('new_ui_asset_not_active')
        for asset in ('original.mjs','pdfjs-6.5.438/pdf.min.mjs','pdfjs-6.5.438/pdf.worker.min.mjs'):
            if request('http://127.0.0.1:8777/privacy-bridge/'+asset)[0]!=200:raise RuntimeError('new_ui_asset_not_active')
        if request('http://127.0.0.1:8777/api/documents/729/privacy_exclusion/')[0] not in (401,403,405):raise RuntimeError('exclusion_route_not_guarded')
        if request('http://127.0.0.1:8777/privacy-bridge/api-key')[0] not in (401,403):raise RuntimeError('api_key_route_not_guarded')
        for area in ('settings','profile','rules'):
            if request('http://127.0.0.1:8777/privacy-bridge/'+area)[0] not in (401,403):raise RuntimeError('settings_route_not_guarded')
        compare_state(before,snapshot())
        if engine.call('GET','/containers/PaperlessNGX/json')['Id']!=backend['Id']:raise RuntimeError('backend_changed_unexpectedly')
        for name in NAMES:
            current=engine.call('GET','/containers/'+name+'/json')
            if current['Config']['Env']!=originals[name]['Config']['Env'] or current['HostConfig']['Binds']!=originals[name]['HostConfig']['Binds']:
                raise RuntimeError('existing_configuration_changed')
        source_changed=True
        for file in ('bridge.py','native_backend.py','pipeline.py','live.py','compose.yaml','Dockerfile','first_page.py','requirements.txt'):
            shutil.copy2(STAGE/file,SOURCE/file)
        for directory in ('gateway','native','tests'):
            shutil.copytree(STAGE/directory,SOURCE/directory,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        source_changed=True
        record.update({'active':True,'new_ids':created});private(backup/'upgrade.json',record)
        (ROOT/'extension-deployment').mkdir(mode=0o700,exist_ok=True)
        private(ROOT/'extension-deployment/active.json',record)
        print(json.dumps({'extension_installed':True,'version':'0.13.1','paperless_backend_unchanged':True,'existing_live_configuration_preserved':True,'previous_journal_rows_preserved':True,'backup_directory':str(backup),'new_cloud_calls':0}),flush=True)
    except Exception as error:
        # Never resume all-page extraction after the user restricted scope.
        # Preserve the private backups and keep the failing upgrade closed.
        try:
            state_now=root_snapshot()
            rules=state_now['tables'].get('privacy_exclusions',{})
        except Exception:rules={'unknown':'fail_closed'}
        if rules or previous=='0.8.0' or state_now.get('tables',{}).get('page_scopes',{}):
            private(backup/'upgrade.json',{**record,'rollback_blocked_to_preserve_privacy_scope':True})
            raise RuntimeError('upgrade_stopped_privacy_scope_prevents_unsafe_downgrade') from None
        restored=True
        try:
            for name,cid in reversed(list(created.items())):engine.call('DELETE','/containers/'+cid+'?force=1')
            for name in renamed:engine.call('POST','/containers/'+originals[name]['Id']+'/rename?name='+name)
            if source_changed:shutil.copytree(backup/'source',SOURCE,dirs_exist_ok=True)
            for name in NAMES:
                old=originals[name]
                engine.call('POST','/containers/'+old['Id']+'/update',{'RestartPolicy':old['HostConfig']['RestartPolicy']})
                engine.call('POST','/containers/'+old['Id']+'/start')
        except Exception:restored=False
        private(backup/'upgrade.json',{**record,'rollback_restored':restored,'failure_category':type(error).__name__})
        raise RuntimeError('upgrade_failed_previous_extension_restored' if restored else 'upgrade_failed_check_private_record') from None


if __name__=='__main__':
    try:main()
    except Exception as error:
        import re
        code=str(error) if re.fullmatch('[a-z_0-9]{1,100}',str(error)) else 'upgrade_stopped_check_local_status'
        print(json.dumps({'extension_installed':False,'category':code}));raise SystemExit(1)
