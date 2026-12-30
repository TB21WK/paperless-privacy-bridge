import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
import bridge as b
import live as l
from native_backend import NativeBackend
from pipeline import PipelineError,digest

VALUE={'title':'Native synthetic invoice','tags':['Invoice'],'document_type':'Invoice','correspondent':None,'created':'2026-11-07'}
class API:
    base='http://PaperlessNGX:8000'
    def __init__(self):
        self.server_time=dt.datetime.now(dt.timezone.utc)
        self.doc={'id':900,'added':(self.server_time-dt.timedelta(seconds=1)).isoformat(),'modified':'2026-11-07T10:00:00Z','content':'Synthetic source','title':'Old','tags':[64],'document_type':None,'correspondent':None,'created':'2026-11-01','owner':3,'permissions':None}
        self.docs=[{'id':703,'added':'2020-01-01T00:00:00Z','tags':[64],'content':'Old placeholder'}]
        for i in (1,659,660):
            self.docs.append(dict(copy.deepcopy(self.doc),id=i,added='2020-01-01T00:00:00Z',tags=[],title='Historical synthetic source'))
    def documents(self):return copy.deepcopy(self.docs)
    def new_documents(self,after):return [d for d in self.documents() if d['id']>after]
    def document(self,i):return next(d for d in self.documents() if d['id']==i)
    def first_page_text(self,i):return 'Safe synthetic text'
    def catalogs(self):return {'tags':[],'document_types':[],'correspondents':[]}
class FakeClient:
    def __init__(self):self.calls=[]
    def key_ready(self):return True
    def cloud(self,text,*request):self.calls.append(text);return copy.deepcopy(VALUE)
    def patch(self,*args):raise AssertionError('native workflow must not PATCH via service account')

class NativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=b.State(self.tmp.name);self.api=API();self.state.baseline(self.api,64)
        self.profile={'people':[{'id':name,'values':[name],'reviewed_categories':sorted(b.CATEGORIES)} for name in b.DEFAULT_PEOPLE]}
        self.state.live=l.Workflow(self.state,self.api,l.Policy(True,True,'06f3a7a1-a46d-4fa5-8a67-845ea4196bad'))
        self.client=FakeClient();self.state.live.client=self.client
        # Synthetic time fixture, never a production snapshot reset.
        with self.state.db:
            self.state.db.execute("UPDATE live_meta SET value=? WHERE key='cutoff'",((dt.datetime.now(dt.timezone.utc)-dt.timedelta(minutes=3)).isoformat(),))
            self.state.record_page_scope(self.api.doc,'Safe synthetic text')
            self.state.live.enroll(self.api.doc,'Safe synthetic text',b.profile_revision(self.profile))
        self.api.docs.append(self.api.doc)
        self.native=NativeBackend(self.state,self.api,self.profile,b.redact,b.profile_complete,b.profile_revision)
    def tearDown(self):self.state.db.close();self.state.lock.close();self.tmp.cleanup()
    def approved(self):
        review=self.native.prepare(900,'1')
        return self.native.approve(900,'1',review['review_token'],'Safe synthetic text')['receipt']
    def snapshot(self):return {'document':copy.deepcopy(self.api.doc),'server_time':dt.datetime.now(dt.timezone.utc).isoformat(),'technical_allowed':True}
    def test_opening_then_cancelling_text_preview_does_not_lock_manual_edits(self):
        prepared=self.native.prepare(900,'1')
        self.assertFalse(self.native.dispatch('/native/write-policy',{'document_id':900,'actor':'1','snapshot':None})['requires_receipt'])
        self.api.doc['title']='Manually changed after cancelling preview'
        with self.assertRaises(PipelineError):self.native.approve(900,'1',prepared['review_token'],'Safe synthetic text')
        self.assertEqual(self.client.calls,[])
    def test_concurrent_requests_only_ever_see_their_own_snapshot(self):
        real_api=self.state.live.api;both=threading.Barrier(2,timeout=5);seen={};errors=[]
        def request(name):
            try:
                snapshot=self.snapshot();snapshot['document']['title']=name
                with self.native.trusted_snapshot(900,snapshot):
                    both.wait() # Neither request waits for the other one.
                    seen[name]=self.state.live.current(900)['title']
                    both.wait()
                seen[name+' after']=self.state.live.current(900)['title']
            except Exception as error:errors.append(type(error).__name__)
        threads=[threading.Thread(target=request,args=(name,)) for name in ('first','second')]
        for thread in threads:thread.start()
        for thread in threads:thread.join(10)
        self.assertEqual(errors,[])
        self.assertEqual(seen,{'first':'first','second':'second','first after':'Old','second after':'Old'})
        self.assertIs(self.state.live.api,real_api)
    def test_verified_reconciliation_releases_durable_write_policy(self):
        receipt=self.approved();prepared=self.native.prepare_save(900,'1',receipt,{'id':900,'title':'Reviewed'})
        self.native.claim_save(900,'1',receipt,prepared['save_token'],prepared['changes'])
        self.api.doc['title']='Reviewed'
        with self.state.db:self.state.db.execute("UPDATE live_jobs SET phase='native_save_uncertain' WHERE id=900")
        self.assertTrue(self.state.live.reconcile(900,digest(self.state.live.row(900))))
        self.assertEqual(self.state.live.row(900)[1],'completed_verified')
        self.assertFalse(self.native.dispatch('/native/write-policy',{'document_id':900,'actor':'1','snapshot':None})['requires_receipt'])
    def test_durable_write_policy_survives_missing_browser_receipt(self):
        body={'document_id':900,'actor':'1','snapshot':None}
        self.assertFalse(self.native.dispatch('/native/write-policy',body)['requires_receipt'])
        receipt=self.approved()
        self.assertTrue(self.native.dispatch('/native/write-policy',body)['requires_receipt'])
        self.assertTrue(self.native.dispatch('/native/write-policy',dict(body,actor='2'))['requires_receipt'])
        prepared=self.native.prepare_save(900,'1',receipt,{'id':900,'title':'Reviewed'})
        self.native.claim_save(900,'1',receipt,prepared['save_token'],prepared['changes'])
        self.api.doc['title']='Reviewed'
        self.native.saved(900,'1',prepared['save_token'],True)
        self.assertFalse(self.native.dispatch('/native/write-policy',body)['requires_receipt'])
    def test_native_approvals_cache_and_result_without_second_cloud_call(self):
        receipt=self.approved()
        self.assertEqual(self.native.result(900,'1',receipt)['proposal'],VALUE)
        again=self.native.prepare(900,'1')
        self.assertTrue(again['cached'])
        self.assertEqual(self.native.result(900,'1',again['receipt'])['proposal'],VALUE)
        self.assertEqual(self.client.calls,['Safe synthetic text'])
    def test_cross_actor_doc_and_spent_review_tokens_fail_closed(self):
        review=self.native.prepare(900,'1')
        with self.assertRaises(PipelineError):self.native.approve(900,'2',review['review_token'],'Safe')
        receipt=self.native.approve(900,'1',review['review_token'],'Safe')['receipt']
        for i,actor in ((900,'2'),(901,'1')):
            with self.assertRaises(PipelineError):self.native.result(i,actor,receipt)
        with self.assertRaises(PipelineError):self.native.approve(900,'1',review['review_token'],'Safe')
        self.assertEqual(len(self.client.calls),1)
    def test_expired_and_changed_source_or_profile_refuse_send(self):
        review=self.native.prepare(900,'1')
        with self.state.db:self.state.db.execute('UPDATE native_reviews SET expires=0')
        with self.assertRaises(PipelineError):self.native.approve(900,'1',review['review_token'],'Safe')
        fresh=self.native.prepare(900,'1')
        self.api.doc['title']='Changed'
        with self.assertRaises(PipelineError):self.native.approve(900,'1',fresh['review_token'],'Safe')
        self.assertEqual(self.client.calls,[])
    def test_native_documents_cannot_be_processed_by_separate_bridge_editor(self):
        self.native.prepare(900,'1')
        row=self.state.live.row(900)
        with self.assertRaises(PipelineError):self.state.live.send(900,digest(row),'Safe',b.profile_revision(self.profile),True,lambda text:text)
        self.approved()
        with self.assertRaises(PipelineError):self.state.live.prepare_plan(900,digest(self.state.live.row(900)),VALUE,b.profile_revision(self.profile))
    def test_save_requires_second_token_exact_plan_and_no_service_patch(self):
        receipt=self.approved()
        changes={'id':900,'title':'User checked title','tags':[64,90]}
        prepared=self.native.prepare_save(900,'1',receipt,changes)
        with self.assertRaises(PipelineError):self.native.claim_save(900,'1',receipt,prepared['save_token'],dict(changes,title='Changed after review'))
        self.assertEqual(self.state.live.row(900)[1],'metadata_review')
        self.native.claim_save(900,'1',receipt,prepared['save_token'],changes)
        self.assertEqual(self.state.live.row(900)[1],'native_save_in_flight')
        # Simulate the normal, permission-checked Paperless save, not a Bridge PATCH.
        self.api.doc.update(changes)
        self.assertTrue(self.native.saved(900,'1',prepared['save_token'],True)['verified'])
        self.assertEqual(self.state.live.row(900)[1],'completed')
        with self.assertRaises(PipelineError):self.native.claim_save(900,'1',receipt,prepared['save_token'],changes)
        self.assertEqual(len(self.client.calls),1)
    def test_write_gate_owner_fields_and_tag_removal_blocked(self):
        receipt=self.approved()
        for changes in ({'id':900,'owner':7},{'id':900,'content':'Raw'},{'id':900,'set_permissions':{}},{'id':900,'tags':[]}):
            with self.assertRaises(PipelineError):self.native.prepare_save(900,'1',receipt,changes)
        self.state.live.policy.write=False
        with self.assertRaises(PipelineError):self.native.prepare_save(900,'1',receipt,{'id':900,'title':'A'})
    def test_trusted_snapshot_avoids_paperless_callback_and_checks_access(self):
        body={'document_id':900,'actor':'1','snapshot':self.snapshot()}
        with patch.object(self.api,'documents',side_effect=AssertionError('callback would deadlock one-worker Paperless')):
            result=self.native.dispatch('/native/prepare',body)
        self.assertFalse(result['cached'])
        self.assertIs(self.state.live.api,self.api)
        bad=copy.deepcopy(body);bad['snapshot']['technical_allowed']=False
        with self.assertRaises(PipelineError):self.native.dispatch('/native/prepare',bad)
        with self.assertRaises(PipelineError):self.native.dispatch('/native/prepare',{'document_id':900,'actor':'1'})
    def test_native_protocol_rejects_prompt_file_and_wrong_clock(self):
        body={'document_id':900,'actor':'1','snapshot':self.snapshot(),'prompt':'Raw prompt'}
        with self.assertRaises(PipelineError):self.native.dispatch('/native/prepare',body)
        body.pop('prompt');body['snapshot']['server_time']='2020-01-01T00:00:00Z'
        with self.assertRaises(PipelineError):self.native.dispatch('/native/prepare',body)
    def test_native_save_inflight_restart_is_uncertain_not_repeated(self):
        receipt=self.approved();changes={'id':900,'title':'Checked'}
        token=self.native.prepare_save(900,'1',receipt,changes)['save_token']
        self.native.claim_save(900,'1',receipt,token,changes)
        self.state.db.close();self.state.lock.close();self.state=b.State(self.tmp.name)
        self.state.live=l.Workflow(self.state,self.api,l.Policy(True,True,'06f3a7a1-a46d-4fa5-8a67-845ea4196bad'))
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')
        self.assertFalse(self.state.live.reconcile(900,digest(self.state.live.row(900))))
    def test_unknown_document_and_separate_old_approval_are_not_enrolled(self):
        with self.assertRaises(PipelineError):self.native.prepare(658,'1')
        self.assertIsNone(self.state.db.execute('SELECT id FROM live_jobs WHERE id=658').fetchone())
        self.assertEqual(self.client.calls,[])
        self.assertEqual(self.state.db.execute('SELECT status FROM documents WHERE id=703').fetchone()[0],'excluded_baseline')
    def test_native_backend_disabled_cloud_does_not_read_document(self):
        self.state.live.policy.cloud=False
        with patch.object(self.api,'documents',side_effect=AssertionError('unexpected read')):
            with self.assertRaises(PipelineError):self.native.prepare(900,'1')

class NativePatchTests(unittest.TestCase):
    def test_patch_is_source_guarded_and_syntactically_valid(self):
        root=Path(__file__).parents[1]/'native'
        spec=importlib.util.spec_from_file_location('native_patch',root/'apply_patch.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with self.assertRaises(ValueError):module.patched({name:'not the pinned source' for name in module.EXPECTED})

if __name__=='__main__':unittest.main()
