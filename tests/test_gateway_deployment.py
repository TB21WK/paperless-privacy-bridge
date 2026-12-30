import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).parents[1]))
from gateway import deployment as d


class DeploymentTests(unittest.TestCase):
    def original(self):
        return {'Id':'a'*64,'Image':d.NATIVE_IMAGE,
                'Config':{'Image':'paperless-ngx-privacy-native:3.4.2-0.5.2','Env':['PAPERLESS_DBHOST=db','SYNTHETIC_SECRET=kept','PAPERLESS_PRIVACY_BRIDGE_ENABLED=true','PAPERLESS_PRIVACY_BRIDGE_URL=http://paperless-privacy-bridge:8080'],
                          'Labels':{'privacy-bridge.native.version':'0.5.2','com.docker.compose.project':'paperlessngx'},'User':'root','Entrypoint':['/init'],'Cmd':[]},
                'HostConfig':{'NetworkMode':'paperlessngx_default','Binds':['/data:/usr/src/paperless/data',d.PAIRING_SOURCE+':'+d.PAIRING_TARGET+':ro'],
                              'PortBindings':{'8000/tcp':[{'HostIp':'','HostPort':'8777'}]},'RestartPolicy':{'Name':'on-failure','MaximumRetryCount':5}},
                'NetworkSettings':{'Networks':{'paperlessngx_default':{'Aliases':['PaperlessNGX','paperless','a'*64]}}}}

    def test_stock_backend_keeps_data_environment_and_network_but_has_no_public_bypass(self):
        original=self.original();unchanged=copy.deepcopy(original);value=d.stock_payload(original)
        self.assertEqual(original,unchanged)
        self.assertEqual(value['Image'],d.STOCK_REFERENCE)
        self.assertEqual(value['Env'],['PAPERLESS_DBHOST=db','SYNTHETIC_SECRET=kept'])
        self.assertEqual(value['HostConfig']['Binds'],['/data:/usr/src/paperless/data'])
        self.assertEqual(value['HostConfig']['PortBindings'],{})
        self.assertEqual(value['HostConfig']['RestartPolicy'],original['HostConfig']['RestartPolicy'])
        self.assertEqual(value['NetworkingConfig']['EndpointsConfig']['paperlessngx_default']['Aliases'],['PaperlessNGX','paperless'])
        self.assertNotIn('privacy-bridge.native.version',value['Labels'])

    def test_unknown_backend_version_and_publication_are_not_silently_replaced(self):
        for change in ('image','port','bind','publish_all'):
            original=self.original()
            if change=='image':original['Image']='unreviewed'
            if change=='port':original['HostConfig']['PortBindings']['8000/tcp'][0]['HostPort']='9999'
            if change=='bind':original['HostConfig']['Binds'][-1]=d.PAIRING_SOURCE+':'+d.PAIRING_TARGET+':rw'
            if change=='publish_all':original['HostConfig']['PublishAllPorts']=True
            with self.subTest(change=change),self.assertRaises(ValueError):d.stock_payload(original)

    def test_existing_network_may_be_referenced_by_its_verified_id(self):
        original=self.original();original['HostConfig']['NetworkMode']='b'*64
        original['NetworkSettings']['Networks']['paperlessngx_default']['NetworkID']='b'*64
        self.assertEqual(d.stock_payload(original)['HostConfig']['NetworkMode'],'b'*64)
        original['HostConfig']['NetworkMode']='c'*64
        with self.assertRaises(ValueError):d.stock_payload(original)

    def test_bridge_image_change_keeps_exact_live_flags_activation_and_mounts(self):
        original=self.original();original['Config']['Image']='paperless-privacy-bridge:0.5.2'
        original['Config']['User']='10001:10001'
        original['Config']['Env']=['CLOUD_ENABLED=true','PAPERLESS_WRITE_ENABLED=true','LIVE_ACTIVATION_ID=synthetic-existing-activation']
        original['HostConfig'].update({'ReadonlyRootfs':True,'CapDrop':['ALL']})
        value=d.independent_bridge_payload(original,'paperless-privacy-bridge:0.6.0')
        self.assertEqual(value['Env'],original['Config']['Env'])
        self.assertEqual(value['HostConfig'],original['HostConfig'])

    def test_portainer_yaml_change_is_minimal_and_idempotent(self):
        text='services:\n  db:\n    image: postgres:16\n    environment:\n      SYNTHETIC_PASSWORD: unchanged\n  paperless:\n    image: paperlessngx/paperless-ngx:latest\n    ports:\n      - "8777:8000"\n    environment:\n      SYNTHETIC_SECRET: unchanged\n  other:\n    image: redis:7\n'
        expected=text.replace('    ports:\n      - "8777:8000"\n','    ports: []\n')
        self.assertEqual(d.without_backend_port(text),expected)
        self.assertEqual(d.without_backend_port(expected),expected)

    def test_additional_or_unexpected_ports_require_review(self):
        for body in ('      - "8778:8000"\n','      - "8777:8000"\n      - "9000:9000"\n'):
            with self.assertRaises(ValueError):d.without_backend_port('services:\n  paperless:\n    ports:\n'+body)

    def test_semantic_comparison_refuses_changes_to_database_or_environment(self):
        before={'services':{'paperless':{'image':'stock','ports':[{'target':8000,'published':'8777'}],'environment':{'SECRET':'synthetic'}},'db':{'image':'postgres:16'}}}
        after=copy.deepcopy(before);after['services']['paperless'].pop('ports')
        d.compare_stack_configs(before,after)
        after['services']['db']['image']='postgres:17'
        with self.assertRaises(ValueError):d.compare_stack_configs(before,after)


if __name__=='__main__':unittest.main()
