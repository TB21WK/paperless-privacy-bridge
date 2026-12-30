"""Replace the manually managed container, retaining settings/volumes and rollback.
Run on the NAS with Docker access. Inspect JSON stays only in a private NAS backup.
"""
import copy
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import socket
import time
import urllib.parse
import urllib.request

NAME='PaperlessNGX'
VERSION='0.5.2'
IMAGE='paperless-ngx-privacy-native:3.4.2-'+VERSION
ORIGINAL_IMAGE='sha256:1135cf639679fb573eabf9af76d87dc1a74868f5830291ae3287e5c6992aedc5'
PREVIOUS_NATIVE_IMAGE='sha256:311523e5e09419210b41b6af622a85b55ef8fe47921a7feb4ada478dce0b0862'
TOKEN='/volume1/docker/paperless-ai/secrets/native_bridge_token'
class DockerHTTP(http.client.HTTPConnection):
    def __init__(self):super().__init__('localhost',timeout=90)
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);self.sock.connect('/var/run/docker.sock')
class Engine:
    def call(self,method,path,body=None,expected=(200,201,204,304)):
        connection=DockerHTTP()
        try:
            connection.request(method,'/v1.45'+path,body=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
            response=connection.getresponse();raw=response.read()
            if response.status not in expected:raise RuntimeError('docker_operation_'+str(response.status))
            return json.loads(raw) if raw else None
        finally:connection.close()


def clone_payload(original):
    labels=original['Config'].get('Labels') or {}
    upgrading=original.get('Image')==PREVIOUS_NATIVE_IMAGE and labels.get('privacy-bridge.native.version')=='0.5.0'
    if original.get('Image')!=ORIGINAL_IMAGE and not upgrading:raise ValueError('unsupported_original_image')
    # NAS/Portainer may normalize the container's stale 3.3.3 image label to
    # the actual 3.4.2 runtime. The immutable original image ID above still
    # has to match exactly; this does not admit another Paperless image.
    if labels.get('org.opencontainers.image.version') not in ('3.3.3','3.4.2'):raise ValueError('unsupported_paperless_version')
    if original['HostConfig'].get('AutoRemove'):raise ValueError('auto_remove_unsupported')
    if original['HostConfig'].get('ContainerIDFile'):raise ValueError('container_id_file_unsupported')
    if original['HostConfig'].get('NetworkMode')!='paperlessngx_default':raise ValueError('unexpected_paperless_network')
    config=copy.deepcopy(original['Config'])
    allowed={'Hostname','Domainname','User','AttachStdin','AttachStdout','AttachStderr','ExposedPorts','Tty','OpenStdin','StdinOnce','Env','Cmd','Healthcheck','ArgsEscaped','Image','Volumes','WorkingDir','Entrypoint','NetworkDisabled','MacAddress','OnBuild','Labels','StopSignal','StopTimeout','Shell'}
    config={key:value for key,value in config.items() if key in allowed}
    config['Image']=IMAGE
    config['Labels']={**labels,'privacy-bridge.native.version':VERSION,'privacy-bridge.paperless.version':'3.4.2'}
    replacements={'PAPERLESS_PRIVACY_BRIDGE_ENABLED':'true','PAPERLESS_PRIVACY_BRIDGE_URL':'http://paperless-privacy-bridge:8080'}
    config['Env']=[value for value in config.get('Env',[]) if value.partition('=')[0] not in replacements]+[key+'='+value for key,value in replacements.items()]
    host=copy.deepcopy(original['HostConfig'])
    binds=list(host.get('Binds') or [])
    pairing=TOKEN+':/run/secrets/privacy_bridge_token:ro'
    found=[value for value in binds if '/run/secrets/privacy_bridge_token' in value]
    if found:
        if not upgrading or found!=[pairing]:raise ValueError('native_mount_already_exists')
    else:binds.append(pairing)
    host['Binds']=binds
    # Preserve anonymous volumes too; never let recreation silently create new data.
    targets={value.split(':')[1] for value in binds if len(value.split(':'))>=2}
    mounts=list(host.get('Mounts') or [])
    targets.update(value.get('Target','') for value in mounts)
    targets.update((host.get('Tmpfs') or {}).keys())
    for mount in original.get('Mounts',[]):
        if mount['Destination'] in targets:continue
        if mount['Type'] not in ('volume','bind'):raise ValueError('unsupported_mount_type')
        source=mount.get('Name') if mount['Type']=='volume' else mount['Source']
        mounts.append({'Type':mount['Type'],'Source':source,'Target':mount['Destination'],'ReadOnly':not mount['RW']})
    if mounts:host['Mounts']=mounts
    endpoints={}
    for name,value in original['NetworkSettings']['Networks'].items():
        if value.get('IPAMConfig'):raise ValueError('static_ip_requires_manual_plan')
        aliases=[alias for alias in value.get('Aliases') or [] if alias not in (original['Id'],original['Id'][:12])]
        if NAME not in aliases:aliases.append(NAME)
        endpoints[name]={'Aliases':aliases}
    return {**config,'HostConfig':host,'NetworkingConfig':{'EndpointsConfig':endpoints}}


def main():
    os.umask(0o077)
    engine=Engine();original=engine.call('GET','/containers/'+NAME+'/json')
    if not original['State']['Running']:raise RuntimeError('original_paperless_not_running')
    image=engine.call('GET','/images/'+urllib.parse.quote(IMAGE,safe='')+'/json')
    if (image['Config'].get('Labels') or {}).get('privacy-bridge.native.version')!=VERSION:raise RuntimeError('native_image_not_verified')
    if original.get('Image')==image.get('Id') and (original['Config'].get('Labels') or {}).get('privacy-bridge.native.version')==VERSION:
        print('native_paperless_already_installed');return
    payload=clone_payload(original)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=Path('/volume1/docker/paperless-ai/native-deploy-backups')/stamp
    backup.mkdir(parents=True,mode=0o700,exist_ok=False)
    inspection=backup/'original-container.json';inspection.write_text(json.dumps(original));inspection.chmod(0o600)
    retired=NAME+'-before-native-'+stamp
    (backup/'rollback.json').write_text(json.dumps({'original_id':original['Id'],'original_name':NAME,'retired_name':retired,'restart_policy':original['HostConfig'].get('RestartPolicy',{}),'installed_version':VERSION,'installed_image':image.get('Id')}))
    new_id=None;renamed=False;stopped=False
    try:
        # Disable restart of the retired container, including across NAS reboot.
        engine.call('POST','/containers/'+original['Id']+'/update',{'RestartPolicy':{'Name':'no','MaximumRetryCount':0}})
        engine.call('POST','/containers/'+original['Id']+'/stop?t=60');stopped=True
        engine.call('POST','/containers/'+original['Id']+'/rename?name='+urllib.parse.quote(retired));renamed=True
        result=engine.call('POST','/containers/create?name='+NAME,payload);new_id=result['Id']
        engine.call('POST','/containers/'+new_id+'/start')
        deadline=time.monotonic()+300
        while time.monotonic()<deadline:
            status=engine.call('GET','/containers/'+new_id+'/json')
            if not status['State']['Running']:raise RuntimeError('native_container_not_running')
            # Verify the actual native asset at the retained host port, without login.
            try:
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open('http://127.0.0.1:8777/privacy-bridge/native.js',timeout=3) as response:
                    body=response.read(100000)
                    if response.status==200 and b'__privacyBridgeNativeInstalled' in body:
                        print(json.dumps({'native_paperless_installed':True,'version':'3.4.2','host_port':8777,'backup_directory':str(backup),'rollback_container':retired}))
                        return
            except Exception:pass
            time.sleep(2)
        raise RuntimeError('native_readiness_not_confirmed')
    except Exception:
        if new_id:
            try:engine.call('POST','/containers/'+new_id+'/stop?t=10')
            except Exception:pass
            try:engine.call('DELETE','/containers/'+new_id+'?force=1')
            except Exception:pass
        if renamed:engine.call('POST','/containers/'+original['Id']+'/rename?name='+NAME)
        engine.call('POST','/containers/'+original['Id']+'/update',{'RestartPolicy':original['HostConfig'].get('RestartPolicy',{})})
        if stopped:engine.call('POST','/containers/'+original['Id']+'/start')
        raise RuntimeError('native_deploy_failed_original_restored') from None

if __name__=='__main__':
    try:main()
    except Exception as error:
        # Error categories only. Docker inspect/env/HTTP bodies can contain secrets.
        allowed={'unsupported_original_image','unsupported_paperless_version','auto_remove_unsupported','container_id_file_unsupported','unexpected_paperless_network','native_mount_already_exists','unsupported_mount_type','static_ip_requires_manual_plan','original_paperless_not_running','native_image_not_verified','native_container_not_running','native_readiness_not_confirmed','native_deploy_failed_original_restored'}
        code=str(error) if str(error) in allowed else 'native_deploy_stopped_check_local_status'
        print(code);raise SystemExit(1)
