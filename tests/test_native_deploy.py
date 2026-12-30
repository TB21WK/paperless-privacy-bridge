import copy
import importlib.util
from pathlib import Path
import unittest
import tempfile
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('native_deploy',Path(__file__).parents[1]/'native/deploy_paperless.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class NativeDeploymentTests(unittest.TestCase):
    def test_normalized_runtime_label_still_requires_exact_original_image(self):
        original=self.fixture();original['Config']['Labels']['org.opencontainers.image.version']='3.4.2'
        self.assertEqual(module.clone_payload(original)['Image'],module.IMAGE)
        original['Image']='sha256:'+'0'*64
        with self.assertRaises(ValueError):module.clone_payload(original)
    def test_complete_install_keeps_private_backup_and_uses_retained_port(self):
        original=self.fixture();original['State']={'Running':True}
        calls=[]
        class FakeEngine:
            def call(self,method,path,body=None,expected=None):
                calls.append((method,path,body))
                if method=='GET' and path=='/containers/PaperlessNGX/json':return original
                if method=='GET' and path.startswith('/images/'):return {'Id':'b'*64,'Config':{'Labels':{'privacy-bridge.native.version':module.VERSION}}}
                if path=='/containers/create?name=PaperlessNGX':return {'Id':'b'*64}
                if method=='GET':return {'State':{'Running':True}}
        class Asset:
            status=200
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,*args):return b'__privacyBridgeNativeInstalled'
        class Opener:
            def open(self,url,timeout):
                self.url=url
                return Asset()
        opener=Opener()
        with tempfile.TemporaryDirectory() as folder,patch.object(module,'Engine',FakeEngine),patch.object(module,'Path',lambda _:Path(folder)),patch.object(module.urllib.request,'build_opener',return_value=opener),patch('builtins.print'):
            module.main()
            saved=list(Path(folder).glob('*/original-container.json'))
            self.assertEqual(len(saved),1)
            self.assertEqual(saved[0].stat().st_mode&0o777,0o600)
        self.assertEqual(opener.url,'http://127.0.0.1:8777/privacy-bridge/native.js')
        self.assertTrue(any(method=='POST' and path.endswith('/stop?t=60') for method,path,_ in calls))
        self.assertFalse(any(method=='DELETE' for method,_,_ in calls))
    def fixture(self):
        return {'Image':module.ORIGINAL_IMAGE,'Id':'a'*64,'Config':{'Labels':{'org.opencontainers.image.version':'3.3.3'},'Env':['KEEP=synthetic'],'User':'','Cmd':['/init'],'Image':'original'},'HostConfig':{'Binds':['/nas/data:/usr/src/paperless/data:rw'],'NetworkMode':'paperlessngx_default','RestartPolicy':{'Name':'unless-stopped'},'PortBindings':{'8000/tcp':[{'HostPort':'8777'}]},'Tmpfs':{'/tmp':'size=16m'}},'Mounts':[{'Destination':'/usr/src/paperless/data','Type':'bind','Source':'/nas/data','RW':True},{'Destination':'/usr/src/paperless/media','Type':'volume','Name':'existing-media','RW':True},{'Destination':'/tmp','Type':'tmpfs','RW':True}],'NetworkSettings':{'Networks':{'paperlessngx_default':{'Aliases':['PaperlessNGX','a'*12]}}}}
    def test_known_native_upgrade_preserves_pairing_mount_without_duplicate(self):
        original=self.fixture();original['Image']=module.PREVIOUS_NATIVE_IMAGE
        original['Config']['Labels']['privacy-bridge.native.version']='0.5.0'
        mount=module.TOKEN+':/run/secrets/privacy_bridge_token:ro'
        original['HostConfig']['Binds'].append(mount)
        payload=module.clone_payload(original)
        self.assertEqual(payload['Image'],module.IMAGE)
        self.assertEqual(payload['HostConfig']['Binds'].count(mount),1)
        original['HostConfig']['Binds'][-1]=mount[:-2]+'rw'
        with self.assertRaises(ValueError):module.clone_payload(original)
    def test_preserves_all_data_ports_existing_environment_and_restart(self):
        original=self.fixture();before=copy.deepcopy(original);value=module.clone_payload(original)
        self.assertEqual(original,before)
        self.assertIn('KEEP=synthetic',value['Env'])
        for field in ('PortBindings','RestartPolicy','Tmpfs'):self.assertEqual(value['HostConfig'][field],original['HostConfig'][field])
        self.assertIn('/nas/data:/usr/src/paperless/data:rw',value['HostConfig']['Binds'])
        self.assertIn(module.TOKEN+':/run/secrets/privacy_bridge_token:ro',value['HostConfig']['Binds'])
        self.assertEqual(value['HostConfig']['Mounts'],[{'Type':'volume','Source':'existing-media','Target':'/usr/src/paperless/media','ReadOnly':False}])
        self.assertEqual(value['NetworkingConfig']['EndpointsConfig']['paperlessngx_default']['Aliases'],['PaperlessNGX'])
    def test_unsupported_original_fails_before_mutation(self):
        for field,value in [('AutoRemove',True),('ContainerIDFile','/somewhere'),('NetworkMode','other')]:
            original=self.fixture();original['HostConfig'][field]=value
            with self.assertRaises(ValueError):module.clone_payload(original)
        original=self.fixture();original['NetworkSettings']['Networks']['paperlessngx_default']['IPAMConfig']={'IPv4Address':'172.1.1.1'}
        with self.assertRaises(ValueError):module.clone_payload(original)
