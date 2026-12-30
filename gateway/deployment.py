"""Pure, narrowly guarded migration transforms; never execute an update here."""
import copy
import re

NATIVE_IMAGE='sha256:f97066c845289f751e248b6ade2367407fe3f6039bbcbaed7d282960bcc6fd16'
STOCK_IMAGE='sha256:1135cf639679fb573eabf9af76d87dc1a74868f5830291ae3287e5c6992aedc5'
STOCK_REFERENCE='paperlessngx/paperless-ngx@sha256:d704e84f88300eb6ab001ab15720a2330ff99169cf9f94d6b8fcc44b63a84c84'
PAIRING_SOURCE='/volume1/docker/paperless-ai/secrets/native_bridge_token'
PAIRING_TARGET='/run/secrets/privacy_bridge_token'
CONFIG_KEYS={'Hostname','Domainname','User','AttachStdin','AttachStdout','AttachStderr',
             'ExposedPorts','Tty','OpenStdin','StdinOnce','Env','Cmd','Healthcheck',
             'ArgsEscaped','Image','Volumes','WorkingDir','Entrypoint','NetworkDisabled',
             'MacAddress','OnBuild','Labels','StopSignal','StopTimeout','Shell'}


def clone(original,image):
    config={k:copy.deepcopy(v) for k,v in original['Config'].items() if k in CONFIG_KEYS}
    host=copy.deepcopy(original['HostConfig'])
    if host.get('AutoRemove') or host.get('ContainerIDFile'):
        raise ValueError('unsupported_container_lifecycle')
    network=original['NetworkSettings']['Networks'].get('paperlessngx_default',{})
    mode=host.get('NetworkMode')
    same_id=(isinstance(mode,str) and re.fullmatch('[a-f0-9]{64}',mode)
             and mode==network.get('NetworkID'))
    if mode!='paperlessngx_default' and not same_id:
        raise ValueError('unexpected_network')
    if host.get('PublishAllPorts'):
        raise ValueError('automatic_port_publication_refused')
    endpoints={}
    for name,value in original['NetworkSettings']['Networks'].items():
        if value.get('IPAMConfig'):raise ValueError('static_ip_requires_review')
        aliases=[a for a in value.get('Aliases') or [] if a not in (original['Id'],original['Id'][:12])]
        endpoints[name]={'Aliases':aliases}
    config['Image']=image
    return {**config,'HostConfig':host,'NetworkingConfig':{'EndpointsConfig':endpoints}}


def stock_payload(original):
    labels=original['Config'].get('Labels') or {}
    if original['Image']!=NATIVE_IMAGE or labels.get('privacy-bridge.native.version')!='0.5.2':
        raise ValueError('unexpected_native_backend')
    payload=clone(original,STOCK_REFERENCE)
    bindings=payload['HostConfig'].get('PortBindings') or {}
    published=bindings.get('8000/tcp') or []
    if len(published)!=1 or published[0].get('HostPort')!='8777' or published[0].get('HostIp','') not in ('','0.0.0.0'):
        raise ValueError('unexpected_backend_publication')
    bindings.pop('8000/tcp')
    payload['HostConfig']['PortBindings']=bindings
    pairing=PAIRING_SOURCE+':'+PAIRING_TARGET+':ro'
    binds=list(payload['HostConfig'].get('Binds') or [])
    matches=[value for value in binds if PAIRING_TARGET in value]
    if matches!=[pairing]:raise ValueError('unexpected_pairing_mount')
    payload['HostConfig']['Binds']=[value for value in binds if value!=pairing]
    # No secret or old native switch is needed by the stock backend.
    payload['Env']=[value for value in payload.get('Env',[]) if value.partition('=')[0]
                    not in ('PAPERLESS_PRIVACY_BRIDGE_ENABLED','PAPERLESS_PRIVACY_BRIDGE_URL')]
    volumes=dict(payload.get('Volumes') or {});volumes.pop(PAIRING_TARGET,None)
    if volumes:payload['Volumes']=volumes
    else:payload.pop('Volumes',None)
    labels=dict(labels)
    labels.pop('privacy-bridge.native.version',None)
    labels.pop('privacy-bridge.paperless.version',None)
    labels['privacy-bridge.access-layer']='external-gateway'
    labels['com.docker.compose.image']=STOCK_IMAGE
    payload['Labels']=labels
    return payload


def independent_bridge_payload(original,image):
    if original['Config'].get('Image')!='paperless-privacy-bridge:0.5.2':
        raise ValueError('unexpected_bridge_version')
    if (original['Config'].get('User')!='10001:10001'
            or not original['HostConfig'].get('ReadonlyRootfs')
            or original['HostConfig'].get('CapDrop')!=['ALL']):
        raise ValueError('unexpected_bridge_privileges')
    return clone(original,image)


def without_backend_port(text):
    """Change only paperless.ports in the existing manual Portainer YAML.

    Resolve both variants through Compose and compare their full structures
    before using this text; credentials and all other content stay on the NAS.
    """
    lines=text.splitlines(keepends=True)
    starts=[i for i,line in enumerate(lines) if re.fullmatch(r'  paperless:\s*\n?',line)]
    if len(starts)!=1:raise ValueError('ambiguous_paperless_service')
    start=starts[0]
    end=next((i for i in range(start+1,len(lines))
              if lines[i].strip() and not lines[i].lstrip().startswith('#')
              and len(lines[i])-len(lines[i].lstrip())<=2),len(lines))
    positions=[i for i in range(start+1,end) if re.match(r'^    ports:',lines[i])]
    if len(positions)!=1:raise ValueError('ambiguous_backend_ports')
    first=positions[0]
    if re.fullmatch(r'    ports:\s*\[\]\s*\n?',lines[first]):return text
    if not re.fullmatch(r'    ports:\s*\n?',lines[first]):raise ValueError('unsupported_ports_style')
    last=next((i for i in range(first+1,end)
               if lines[i].strip() and not lines[i].lstrip().startswith('#')
               and len(lines[i])-len(lines[i].lstrip())<=4),end)
    items=[line.strip() for line in lines[first+1:last]
           if line.strip() and not line.lstrip().startswith('#')]
    if len(items)!=1 or not re.fullmatch(r'''-\s*['"]?8777:8000['"]?\s*(?:#.*)?''',items[0]):
        raise ValueError('unexpected_stack_port_mapping')
    return ''.join(lines[:first]+['    ports: []\n']+lines[last:])


def compare_stack_configs(before,after):
    old=copy.deepcopy(before);new=copy.deepcopy(after)
    old_service=old['services']['paperless'];new_service=new['services']['paperless']
    ports=old_service.pop('ports',[]);new_ports=new_service.pop('ports',[])
    if len(ports)!=1 or ports[0].get('target')!=8000 or str(ports[0].get('published'))!='8777' or new_ports:
        raise ValueError('unexpected_resolved_ports')
    if old!=new:raise ValueError('unrelated_stack_change_refused')
