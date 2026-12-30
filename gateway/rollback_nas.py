"""Reversible return from this migration, before any subsequent backend upgrade.

No document, journal or database restore. Refuse changed containers or a later
Paperless version: database migrations then require their own recovery plan.
"""
import json
from pathlib import Path
import shutil
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from native.deploy_paperless import Engine
from gateway.migrate_nas import ACTIVE, STACK, SOURCE, STOCK_IMAGE, atomically_write, digest, state_snapshot


def main():
    record=json.loads(ACTIVE.read_text())
    if record.get('active') is not True:raise RuntimeError('no_active_migration')
    engine=Engine();backup=Path(record['backup_directory'])
    originals=json.loads((backup/'original-containers.json').read_text())
    current={n:engine.call('GET','/containers/'+n+'/json') for n in ('PaperlessNGX','paperless-privacy-bridge')}
    for name,item in current.items():
        if item['Id']!=record['new_ids'][name]:raise RuntimeError('container_changed_since_migration')
    if current['PaperlessNGX']['Image']!=STOCK_IMAGE:raise RuntimeError('later_paperless_version_requires_database_recovery_plan')
    if digest(STACK.read_bytes())!=record['stack_after_sha256']:raise RuntimeError('stack_changed_since_migration')
    for name,item in originals.items():
        old=engine.call('GET','/containers/'+item['Id']+'/json')
        if old['State']['Running']:raise RuntimeError('old_container_unexpectedly_running')
    state_snapshot() # No interrupted cloud or save operation may be rolled back.
    if sys.argv[1:]==['--check']:
        print('rollback_preflight_ok; no_services_changed');return
    if sys.argv[1:]:raise RuntimeError('unexpected_argument')
    for name in ('privacy-frontend','privacy-gateway'):
        engine.call('POST','/containers/'+name+'/stop?t=30')
    for name in ('PaperlessNGX','paperless-privacy-bridge'):
        engine.call('POST','/containers/'+current[name]['Id']+'/stop?t=60')
        engine.call('POST','/containers/'+current[name]['Id']+'/update',{'RestartPolicy':{'Name':'no','MaximumRetryCount':0}})
        engine.call('POST','/containers/'+current[name]['Id']+'/rename?name='+name+'-after-gateway-rollback-'+current[name]['Id'][:12])
    atomically_write(STACK,(backup/'portainer-stack.yml').read_bytes())
    for file in (backup/'source-before').iterdir():shutil.copy2(file,SOURCE/file.name)
    for name,item in originals.items():
        engine.call('POST','/containers/'+item['Id']+'/rename?name='+name)
        engine.call('POST','/containers/'+item['Id']+'/update',{'RestartPolicy':item['HostConfig']['RestartPolicy']})
        engine.call('POST','/containers/'+item['Id']+'/start')
    for name in ('privacy-frontend','privacy-gateway'):
        engine.call('POST','/containers/'+name+'/update',{'RestartPolicy':{'Name':'no','MaximumRetryCount':0}})
    record['active']=False
    ACTIVE.write_text(json.dumps(record));ACTIVE.rename(ACTIVE.with_name('rolled-back.json'))
    print('previous_containers_restored; verify_editor_before_next_update')


if __name__=='__main__':
    try:main()
    except Exception as error:
        import re
        code=str(error) if re.fullmatch('[a-z_]{1,90}',str(error)) else 'rollback_stopped_check_private_record'
        print(code);raise SystemExit(1)
