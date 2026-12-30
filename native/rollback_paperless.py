"""Run on NAS: python3 native/rollback_paperless.py BACKUP_DIRECTORY.
Restore retained original container. No volumes are removed or environment printed.
"""
import json
from pathlib import Path
import sys
from deploy_paperless import Engine,NAME

def main(directory):
    root=Path('/volume1/docker/paperless-ai/native-deploy-backups').resolve()
    folder=Path(directory).resolve()
    if folder.parent!=root:raise ValueError('invalid_backup_directory')
    state=json.loads((folder/'rollback.json').read_text())
    engine=Engine()
    current=engine.call('GET','/containers/'+NAME+'/json')
    if current['Id']==state['original_id']:
        print('original_already_restored');return
    if (current['Config'].get('Labels') or {}).get('privacy-bridge.native.version')!=state.get('installed_version','0.5.0'):raise ValueError('unexpected_current_container')
    if state.get('installed_image') and current['Image']!=state['installed_image']:raise ValueError('unexpected_current_image')
    original=engine.call('GET','/containers/'+state['original_id']+'/json')
    if original['Name']!='/'+state['retired_name']:raise ValueError('unexpected_original_container')
    # Preserve the extension container too; never delete data/volumes on rollback.
    engine.call('POST','/containers/'+current['Id']+'/update',{'RestartPolicy':{'Name':'no','MaximumRetryCount':0}})
    engine.call('POST','/containers/'+current['Id']+'/stop?t=60')
    engine.call('POST','/containers/'+current['Id']+'/rename?name=PaperlessNGX-native-rolled-back-'+current['Id'][:12])
    engine.call('POST','/containers/'+original['Id']+'/rename?name='+NAME)
    engine.call('POST','/containers/'+original['Id']+'/update',{'RestartPolicy':state['restart_policy']})
    engine.call('POST','/containers/'+original['Id']+'/start')
    print('original_container_restored; volumes_retained')

if __name__=='__main__':
    try:main(sys.argv[1])
    except Exception:
        print('rollback_stopped_check_container_status; no_secret_output');raise SystemExit(1)
