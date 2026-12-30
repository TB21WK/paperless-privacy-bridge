import copy
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
import bridge as b
import live as l
from pipeline import PipelineError,digest

ACTIVATION='de778368-e87d-497d-a725-ac1fc3edb1b5'
VALUE={'title':'Reviewed synthetic invoice','tags':['Invoice'],'document_type':'Invoice','correspondent':None,'created':'2026-11-07'}
class API:
    base='http://PaperlessNGX:8000'
    def __init__(self):
        self.server_time=dt.datetime.now(dt.timezone.utc)
        self.docs=[{'id':703,'added':'2020-01-01T00:00:00Z','tags':[64],'content':'Historical placeholder'}]
        self.items={'tags':[{'id':91,'name':'Invoice'}],'document_types':[{'id':6,'name':'Invoice'}],'correspondents':[]}
    def documents(self): return copy.deepcopy(self.docs)
    def catalogs(self): return copy.deepcopy(self.items)

class FakeClient:
    def __init__(self,api): self.api=api;self.sends=[];self.patches=[]
    def key_ready(self): return True
    def cloud(self,text,*request): self.sends.append(text);return copy.deepcopy(VALUE)
    def patch(self,i,plan):
        self.patches.append((i,copy.deepcopy(plan)))
        doc=next(d for d in self.api.docs if d['id']==i)
        doc.update(copy.deepcopy(plan));doc['modified']='2026-11-07T12:00:00Z'
        return copy.deepcopy(doc)

class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=b.State(self.tmp.name);self.api=API();self.state.baseline(self.api,64)
        self.policy=l.Policy(True,True,ACTIVATION)
        self.flow=l.Workflow(self.state,self.api,self.policy);self.client=FakeClient(self.api);self.flow.client=self.client
        self.doc={'id':900,'added':(dt.datetime.now(dt.timezone.utc)+dt.timedelta(minutes=5)).isoformat(),'modified':'2026-11-07T10:00:00Z','content':'Fictional unfiltered source','title':'Old title','tags':[64,2],'document_type':None,'correspondent':None,'created':'2026-11-01','owner':3,'permissions':{'view':7}}
        self.api.docs.append(self.doc)
        with self.state.db:
            self.state.record_page_scope(self.doc,'Reviewed sanitized text')
            self.flow.enroll(self.doc,'Reviewed sanitized text','profile')
    def tearDown(self): self.state.db.close();self.state.lock.close();self.tmp.cleanup()
    def rev(self): return digest(self.flow.row(900))
    def send(self): self.flow.send(900,self.rev(),'Reviewed sanitized text','profile',True,lambda value:value)
    def plan(self): self.send();self.flow.prepare_plan(900,self.rev(),VALUE,'profile')
    def test_full_two_approval_flow_preserves_owner_permissions_content_and_tags(self):
        original=copy.deepcopy(self.doc)
        self.plan()
        self.assertEqual(self.client.patches,[])
        self.assertEqual(self.flow.row(900)[1],'patch_review')
        self.flow.apply(900,self.rev(),'profile')
        self.assertEqual(self.flow.row(900)[1],'completed')
        self.assertEqual(self.doc['tags'],[2,64,91])
        for key in ('owner','permissions','content'):self.assertEqual(self.doc[key],original[key])
        self.assertEqual(len(self.client.sends),1);self.assertEqual(len(self.client.patches),1)
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        with self.assertRaises(PipelineError):self.send()
    def test_default_policy_never_reads_secret_or_sends(self):
        client=l.Client(self.api,l.Policy())
        with patch.object(l.Path,'read_text',side_effect=AssertionError('secret touched')):
            with self.assertRaises(PipelineError): client.cloud('Text')
            with self.assertRaises(PipelineError): client.patch(900,{'title':'A'})
        self.assertEqual(l.Policy().cloud,False);self.assertEqual(l.Policy().write,False)
    def test_invalid_activation_and_flags(self):
        with self.assertRaises(ValueError):l.Policy(True,False,'')
        with self.assertRaises(PipelineError):l.Policy(False,True,ACTIVATION)
        with patch.dict(l.os.environ,{'CLOUD_ENABLED':'yes'}):
            with self.assertRaises(PipelineError):l.Policy.environment()
    def test_old_docs_and_incomplete_profile_have_no_retroactive_access(self):
        old=dict(self.doc,id=901,added='2020-01-01T00:00:00Z')
        recent=dict(self.doc,id=902,added=dt.datetime.now(dt.timezone.utc).isoformat())
        with self.state.db:
            self.flow.enroll(old,'Text','profile');self.flow.enroll(recent,'Text','profile')
        for i in (703,901,902):
            with self.assertRaises(PipelineError):self.flow.row(i)
        with self.assertRaises(PipelineError):self.flow.send(900,self.rev(),'Text','profile',False,lambda value:value)
        self.assertEqual(self.client.sends,[])
    def test_existing_profile_or_document_changes_and_stale_forms_block_cloud(self):
        with self.assertRaises(PipelineError):self.flow.send(900,'old','Text','profile',True,lambda value:value)
        with self.assertRaises(PipelineError):self.flow.send(900,self.rev(),'Text','changed profile',True,lambda value:value)
        self.doc['tags'].append(92)
        with self.assertRaises(PipelineError):self.send()
        self.assertEqual(self.client.sends,[])
    def test_known_private_values_in_edited_text_rejected(self):
        with self.assertRaises(PipelineError):self.flow.send(900,self.rev(),'Sensitive test value','profile',True,lambda value:'[PRIVATE]')
        self.assertEqual(self.client.sends,[])
    def test_send_claim_is_durable_before_external_call(self):
        def fake(text,*request):
            self.assertEqual(self.flow.row(900)[1],'cloud_in_flight')
            return copy.deepcopy(VALUE)
        self.client.cloud=fake;self.send()
        self.assertEqual(self.flow.row(900)[1],'metadata_review')
    def test_cloud_timeout_never_retried_and_no_raw_error_saved(self):
        self.client.cloud=lambda text,*request:(_ for _ in ()).throw(TimeoutError('secret details'))
        with self.assertRaises(PipelineError):self.send()
        self.assertEqual(self.flow.row(900)[1],'cloud_uncertain')
        self.assertEqual(self.flow.row(900)[9],'timeout')
        self.assertNotIn('secret details',repr(self.flow.row(900)))
        with self.assertRaises(PipelineError):self.send()
    def test_patch_requires_second_approval_preview_and_write_flag(self):
        self.send()
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        self.flow.prepare_plan(900,self.rev(),VALUE,'profile');self.policy.write=False
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        self.assertEqual(self.client.patches,[])
    def test_catalog_change_blocks_approved_plan(self):
        self.plan();self.api.items['tags'][0]['name']='Renamed'
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        self.assertEqual(self.client.patches,[])
    def test_concurrent_document_change_blocks_before_patch(self):
        self.plan();self.doc['title']='Human edit'
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        self.assertEqual(self.doc['title'],'Human edit');self.assertEqual(self.client.patches,[])
    def test_patch_claim_is_durable_and_postcheck_detects_races(self):
        original=self.client.patch
        def fake(i,plan):
            self.assertEqual(self.flow.row(i)[1],'patch_in_flight')
            result=original(i,plan);self.doc['content']='Changed concurrently';return result
        self.client.patch=fake;self.plan()
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        self.assertEqual(self.flow.row(900)[1],'patch_uncertain')
        self.assertFalse(self.flow.reconcile(900,self.rev()))
        self.assertEqual(len(self.client.patches),1)
    def test_patch_lost_response_reconciles_without_writing_again(self):
        original=self.client.patch
        def fake(i,plan):original(i,plan);raise TimeoutError()
        self.client.patch=fake;self.plan()
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
        self.assertEqual(self.flow.row(900)[1],'patch_uncertain')
        self.assertTrue(self.flow.reconcile(900,self.rev()))
        self.assertEqual(self.flow.row(900)[1],'completed_verified')
        self.assertEqual(len(self.client.patches),1)
    def test_restart_preserves_cutoff_and_turns_inflight_into_uncertain(self):
        meta=list(self.state.db.execute('SELECT * FROM live_meta ORDER BY key'))
        self.flow.claim(900,'patch_in_flight','test_claim')
        self.state.db.close();self.state.lock.close();self.state=b.State(self.tmp.name)
        self.flow=l.Workflow(self.state,self.api,self.policy)
        self.assertEqual(self.flow.row(900)[1],'patch_uncertain')
        self.assertEqual(meta,list(self.state.db.execute('SELECT * FROM live_meta ORDER BY key')))
        with self.assertRaises(PipelineError):self.flow.apply(900,self.rev(),'profile')
    def test_activation_cannot_be_replaced_to_reprocess_archive(self):
        with self.assertRaises(PipelineError):l.Workflow(self.state,self.api,l.Policy(True,False,'dd21e22c-c118-49e1-a544-4eb62fca0f7a'))
    def test_return_to_edit_invalidates_old_preview(self):
        self.plan();revision=self.rev();self.flow.edit_plan(900,revision,'profile')
        self.assertEqual(self.flow.row(900)[1],'metadata_review')
        with self.assertRaises(PipelineError):self.flow.apply(900,revision,'profile')
    def test_real_client_builds_only_whitelisted_request_with_mocked_network(self):
        from unittest.mock import MagicMock
        client=l.Client(self.api,self.policy);opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps({'stop_reason':'end_turn','content':[{'type':'text','text':json.dumps(VALUE)}]}).encode()
        with patch.object(l.Path,'read_text',return_value='synthetic-key'),patch.object(l.urllib.request,'build_opener',return_value=opener):
            self.assertEqual(client.cloud('Only approved text'),VALUE)
        req=opener.open.call_args.args[0]
        body=json.loads(req.data)
        self.assertEqual(body['thinking'],{'type':'disabled'})
        self.assertEqual(body['messages'][0]['content'][0]['text'],'Only approved text')
        self.assertNotIn('Original',str(body));self.assertNotIn('catalog',str(body['messages']))
        with self.assertRaises(PipelineError):client.patch(900,{'owner':8})

if __name__=='__main__':unittest.main()
