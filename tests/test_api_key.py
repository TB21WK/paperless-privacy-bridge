"""Key maintenance through Paperless; synthetic keys and mocked network only."""
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).parents[1]))
import live as l
import test_gateway as fixture
from gateway.adapter import Denied
from pipeline import PipelineError

KEY='sk-ant-api03-'+'S'*40+'wxyz'
OTHER='sk-ant-api03-'+'T'*40+'abcd'
ROUTE='/privacy-bridge/api-key'


class KeyFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.dir=Path(self.tmp.name)
        self.secret=self.dir/'nas_secret'
        self.patch=patch.object(l,'KEY_SECRET',str(self.secret));self.patch.start()
        self.state=self.dir/'state';self.state.mkdir();self.keys=l.KeyFile(self.state)
    def tearDown(self):self.patch.stop();self.tmp.cleanup()

    def test_paperless_key_outranks_nas_secret_and_removal_restores_it(self):
        self.assertEqual(self.keys.status(),{'source':None,'ending':''})
        self.secret.write_text(OTHER+'\n')
        self.assertEqual(self.keys.status(),{'source':'nas','ending':'abcd'})
        self.keys.save(KEY)
        self.assertEqual(self.keys.status(),{'source':'paperless','ending':'wxyz'})
        self.assertEqual(stat.S_IMODE(self.keys.path.stat().st_mode),0o600)
        self.assertEqual([p.name for p in self.state.iterdir()],['anthropic_api_key'])
        self.assertEqual(self.secret.read_text(),OTHER+'\n')
        self.keys.remove();self.assertEqual(self.keys.status()['source'],'nas')

    def test_symlink_is_refused(self):
        self.secret.write_text(OTHER);self.keys.path.symlink_to(self.secret)
        for action in (self.keys.status,self.keys.remove,lambda:self.keys.save(KEY)):
            with self.assertRaises(PipelineError):action()
        self.assertEqual(self.secret.read_text(),OTHER)

    def test_failed_write_keeps_old_key_and_leaves_no_copy(self):
        self.keys.save(KEY)
        with patch.object(l.os,'replace',side_effect=OSError):
            with self.assertRaises(OSError):self.keys.save(OTHER)
        self.assertEqual(self.keys.path.read_text(),KEY+'\n');self.assertEqual(len(list(self.state.iterdir())),1)

    def test_model_call_uses_the_maintained_key(self):
        self.keys.save(KEY);opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=b'{}'
        client=l.Client(None,l.Policy(True,False,'8e73a986-5abd-435f-8b27-b02450fac4cf'),self.keys)
        with patch.object(l.urllib.request,'build_opener',return_value=opener),patch.object(l,'parse_message',return_value={}):client.cloud('Approved')
        self.assertEqual(opener.open.call_args.args[0].get_header('X-api-key'),KEY)

    def test_check_is_read_only_and_maps_outcomes(self):
        client=l.Client(None,l.Policy(True,False,'8e73a986-5abd-435f-8b27-b02450fac4cf'),self.keys)
        for outcome,expected in [(b'{"type":"model"}','valid'),(b'<html>','unavailable'),(400,'workspace'),(401,'rejected'),(403,'rejected'),(404,'model'),(429,'unavailable'),(529,'unavailable'),(TimeoutError(),'unavailable')]:
            opener=MagicMock()
            if isinstance(outcome,bytes):opener.open.return_value.__enter__.return_value.read.return_value=outcome
            else:opener.open.side_effect=outcome if isinstance(outcome,Exception) else urllib.error.HTTPError('u',outcome,'x',{},io.BytesIO(b''))
            with patch.object(l.urllib.request,'build_opener',return_value=opener):self.assertEqual(client.check_key(KEY),expected)
            request=opener.open.call_args.args[0]
            self.assertEqual((request.get_method(),request.data,request.full_url),('GET',None,'https://api.anthropic.com/v1/models/claude-haiku-5-5'))

    def test_disabled_cloud_never_contacts_anthropic(self):
        with patch.object(l.urllib.request,'build_opener',side_effect=AssertionError('network')):
            self.assertEqual(l.Client(None,l.Policy(),self.keys).check_key(KEY),'unchecked')

    def test_key_format(self):
        self.assertTrue(l.valid_key(KEY))
        for value in (None,'','sk-ant-short',KEY+'\nX-Evil: 1',KEY+' x','sk-ant-admin01-'+'S'*40,'sk-other-'+'S'*40):self.assertFalse(l.valid_key(value))


class ApiKeyRouteTests(unittest.TestCase):
    call=fixture.GatewayTests.call
    def setUp(self):
        fixture.GatewayTests.setUp(self)
        self.keys=l.KeyFile(self.state.directory);self.outcome='valid';self.checked=[]
        client=self.state.live.client;client.keys=self.keys
        client.check_key=lambda key,*model:self.checked.append(key) or self.outcome
        self.patch=patch.object(l,'KEY_SECRET',self.tmp.name+'/missing');self.patch.start()
    def tearDown(self):self.patch.stop();fixture.GatewayTests.tearDown(self)
    def denied(self,code,*args):
        with self.assertRaises(Denied) as caught:self.call(*args)
        self.assertEqual(caught.exception.code,code);self.assertNotIn(KEY,str(vars(caught.exception)))

    def test_admin_saves_reads_and_removes_without_key_disclosure(self):
        first=json.loads(self.call('GET',ROUTE).body)
        self.assertEqual((first['source'],first['csrf_token']),(None,'c'*32))
        saved=self.call('POST',ROUTE,{'key':KEY})
        self.assertEqual(json.loads(saved.body),{'result':'valid','source':'paperless','ending':'wxyz'})
        shown=self.call('GET',ROUTE);self.assertNotIn(KEY.encode(),saved.body+shown.body)
        self.assertEqual(self.keys.path.read_text().strip(),KEY)
        self.assertEqual(json.loads(self.call('DELETE',ROUTE).body)['source'],None)
        # The key goes to the bridge only, never to Paperless itself.
        self.assertFalse([c for c in self.transport.calls if c[0]=='paperless' and KEY in repr(c)])
        self.assertEqual(self.model_calls,0)

    def test_non_admin_is_refused_for_every_method(self):
        self.transport.superuser=False
        for args in (('GET',ROUTE),('POST',ROUTE,{'key':KEY}),('DELETE',ROUTE)):self.denied('privacy_administrator',*args)
        self.assertFalse([c for c in self.transport.calls if c[0]=='bridge']);self.assertFalse(self.keys.path.exists())

    def test_changes_require_csrf_and_known_origin(self):
        for method,value in (('POST',{'key':KEY}),('DELETE',None)):
            self.denied('csrf',method,ROUTE,value,{'X-CSRFToken':'d'*32})
            self.denied('origin',method,ROUTE,value,{'Origin':'http://other.test'})
        self.denied('paperless_permission','GET',ROUTE,None,{'Cookie':'csrftoken='+'c'*32})
        self.assertFalse(self.keys.path.exists())

    def test_rejected_keys_never_replace_the_old_one(self):
        self.keys.save(OTHER)
        for outcome,code in (('rejected','api_key_rejected'),('workspace','api_key_workspace'),('model','api_key_model'),('unavailable','api_key_unavailable')):
            self.outcome=outcome;self.denied(code,'POST',ROUTE,{'key':KEY})
        self.checked.clear();self.denied('api_key_format','POST',ROUTE,{'key':'wrong'});self.assertEqual(self.checked,[])
        self.denied('api_key_format','POST',ROUTE,{'key':KEY,'extra':1})
        self.assertEqual(self.keys.path.read_text().strip(),OTHER)

    def test_missing_key_blocks_review_before_the_one_time_send(self):
        self.state.live.client.key_ready=lambda:False
        with self.assertRaises(PipelineError) as caught:
            with self.native.trusted_snapshot(900,{'document':{k:self.api.doc[k] for k in ('id','added','modified','content','title','tags','document_type','correspondent','created','owner','permissions')},'server_time':fixture.dt.datetime.now(fixture.dt.timezone.utc).isoformat(),'technical_allowed':True}):self.native.prepare(900,'7')
        self.assertEqual(str(caught.exception),'api_key_missing')
        self.assertEqual(self.state.live.row(900)[1],'text_review');self.assertEqual(self.model_calls,0)

    def test_missing_key_is_explained_by_the_gateway(self):
        self.transport.request=lambda target,*a:fixture.Reply.json({'error':'api_key_missing'},423)
        with self.assertRaises(Denied) as caught:self.gateway.bridge('prepare',900,'7')
        self.assertEqual((caught.exception.status,caught.exception.code),(423,'api_key_missing'))


if __name__=='__main__':unittest.main()
