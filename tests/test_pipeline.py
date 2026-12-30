import datetime as dt
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
import pipeline as p
import bridge as b

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.state=b.State(self.tmp.name)
        self.flow=p.PreviewPipeline(self.state)
        self.doc={'id':900,'added':(dt.datetime.now(dt.timezone.utc)+dt.timedelta(minutes=3)).isoformat(),'content':'Unfiltered fictional source','tags':[64,2],'title':'Original','created':'2026-11-01','owner':3,'permissions':{}}
        self.catalogs={'tags':[{'id':9,'name':'Invoice'}],'document_types':[{'id':4,'name':'Invoice'}],'correspondents':[{'id':6,'name':'Example Company'}]}
        self.value={'title':'Checked Invoice','tags':['Invoice'],'document_type':'Invoice','correspondent':'Example Company','created':'2026-11-07'}
        with self.state.db: self.flow.enroll(self.doc,'Sanitized example','profile-a')
    def tearDown(self):
        self.state.db.close();self.state.lock.close();self.tmp.cleanup()
    def rev(self): return p.digest(self.flow.row(900))
    def first(self): self.flow.simulate_claude(900,self.rev(),'Sanitized edited example',self.doc,'profile-a',True)
    def test_real_transports_refuse_before_secret_or_network_access(self):
        adapter=p.LockedTransports('http://PaperlessNGX:8000','future-model')
        with patch.object(p.Path,'read_text',side_effect=AssertionError('secret touched')), patch.object(p.urllib.request,'build_opener',side_effect=AssertionError('network touched')):
            with self.assertRaises(p.PipelineError): adapter.claude('Sanitized')
            with self.assertRaises(p.PipelineError): adapter.patch(900,{'title':'X'})
    def test_message_contains_only_checked_text(self):
        req=p.message_request('Only approved text','future-model')
        self.assertEqual(req['messages'],[{'role':'user','content':[{'type':'text','text':'Only approved text'}]}])
        self.assertNotIn('source',json.dumps(req));self.assertNotIn('catalog',json.dumps(req['messages']))
        self.assertEqual(set(req),{'model','max_tokens','system','messages'})
    def test_live_request_uses_supported_strict_schema_and_only_checked_text(self):
        req=p.structured_message_request('Only checked synthetic text','claude-haiku-5-5')
        self.assertEqual(req['messages'],[{'role':'user','content':[{'type':'text','text':'Only checked synthetic text'}]}])
        self.assertEqual(req['thinking'],{'type':'disabled'})
        self.assertEqual(req['max_tokens'],2048)
        schema=req['output_config']['format']['schema']
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(set(schema['required']),{'title','tags','document_type','correspondent','created'})
        def validate(node):
            if isinstance(node,dict):
                self.assertFalse(set(node)&{'maxLength','minLength','maxItems','minimum','maximum'})
                for value in node.values():validate(value)
            elif isinstance(node,list):
                for value in node:validate(value)
        validate(schema)
        self.assertNotIn('tools',req)
    def test_larger_models_think_and_every_request_keeps_the_fixed_rules(self):
        for model in ('claude-sonnet-5-6','claude-opus-5-6'):
            req=p.structured_message_request('Checked',model,'Titel auf Englisch.')
            # Switching thinking off is refused by these models.
            self.assertNotIn('thinking',req);self.assertEqual((req['max_tokens'],req['output_config']['effort']),(8000,'low'))
            self.assertEqual(req['system'],p.FIXED_INSTRUCTIONS+'\n\nTitel auf Englisch.');self.assertIn('format',req['output_config'])
        self.assertNotIn('effort',p.structured_message_request('Checked',p.DEFAULT_MODEL)['output_config'])
        with self.assertRaises(p.PipelineError):p.structured_message_request('Checked','other-model')
    def test_model_failure_categories_do_not_include_response_text(self):
        from live import safe_failure
        for response,reason in [({'stop_reason':'max_tokens'},'model_output_truncated'),({'stop_reason':'refusal'},'model_refused'),({'stop_reason':'schema_enforcement_failed','content':[]},'model_schema_failed'),({'stop_reason':'end_turn','content':[{'type':'text','text':'private invalid text'}]},'model_json_invalid')]:
            with self.assertRaises(p.PipelineError) as caught:p.parse_message(response)
            self.assertEqual(safe_failure(caught.exception),reason)
            self.assertNotIn('private',str(caught.exception))
    def test_adapter_request_plan_with_mocked_io(self):
        from unittest.mock import MagicMock
        adapter=p.LockedTransports('http://PaperlessNGX:8000','future-model')
        response=MagicMock()
        response.__enter__.return_value.read.return_value=json.dumps({'stop_reason':'end_turn','content':[{'type':'text','text':json.dumps(self.value)}]}).encode()
        opener=MagicMock()
        opener.open.return_value=response
        with patch.object(p,'REAL_TRANSPORTS_ALLOWED',True), patch.object(p.Path,'read_text',return_value='synthetic-key'), patch.object(p.urllib.request,'build_opener',return_value=opener):
            self.assertEqual(adapter.claude('Sanitized only'),self.value)
        req=opener.open.call_args.args[0]
        self.assertEqual(req.full_url,'https://api.anthropic.com/v1/messages')
        self.assertEqual(req.get_header('Anthropic-version'),'2026-10-21')
        self.assertEqual(json.loads(req.data)['messages'][0]['content'][0]['text'],'Sanitized only')
        self.assertFalse(p.REAL_TRANSPORTS_ALLOWED)
    def test_adapter_rejects_forbidden_patch_fields(self):
        adapter=p.LockedTransports('http://PaperlessNGX:8000','future-model')
        for payload in ({'owner':3},{'permissions':{}},{'content':'Source'},{'storage_path':4}):
            with self.assertRaises(p.PipelineError): adapter.patch(900,payload)
    def test_guard_period_does_not_enroll(self):
        recently_added=dict(self.doc,id=901,added=dt.datetime.now(dt.timezone.utc).isoformat())
        with self.state.db: self.flow.enroll(recently_added,'Sanitized','profile-a')
        with self.assertRaises(p.PipelineError): self.flow.row(901)

    def test_two_approvals_required_and_tags_preserved(self):
        with self.assertRaises(p.PipelineError): self.flow.simulate_patch(900,self.rev(),self.value,self.doc,'profile-a',self.catalogs)
        self.first()
        plan=self.flow.simulate_patch(900,self.rev(),self.value,self.doc,'profile-a',self.catalogs)
        self.assertEqual(plan['tags'],[2,9,64])
        self.assertNotIn('owner',plan);self.assertNotIn('permissions',plan);self.assertNotIn('content',plan)
        self.assertEqual(self.flow.row(900)[1],'simulated_done')
        with self.assertRaises(p.PipelineError): self.flow.simulate_patch(900,self.rev(),self.value,self.doc,'profile-a',self.catalogs)
    def test_old_documents_and_existing_freigaben_excluded(self):
        old=dict(self.doc,id=703,added='2020-01-01T00:00:00Z')
        with self.state.db: self.flow.enroll(old,'Example','profile-a')
        with self.assertRaises(p.PipelineError): self.flow.row(703)
        with self.assertRaises(p.PipelineError): self.flow.row(707)
    def test_profile_document_form_and_incomplete_changes_fail_closed(self):
        for revision,current,profile,complete in [('stale',self.doc,'profile-a',True),(self.rev(),dict(self.doc,title='Changed'),'profile-a',True),(self.rev(),self.doc,'changed-profile',True),(self.rev(),self.doc,'profile-a',False)]:
            with self.assertRaises(p.PipelineError): self.flow.simulate_claude(900,revision,'Text',current,profile,complete)
        self.assertEqual(self.flow.row(900)[1],'await_text_review')
    def test_journal_survives_restart_without_duplicate_action(self):
        self.first()
        cutoff=self.state.db.execute('select value from pipeline_meta').fetchone()
        self.state.db.close();self.state.lock.close()
        self.state=b.State(self.tmp.name);self.flow=p.PreviewPipeline(self.state)
        self.assertEqual(self.flow.row(900)[1],'await_metadata_review')
        self.assertEqual(cutoff,self.state.db.execute('select value from pipeline_meta').fetchone())
        with self.assertRaises(p.PipelineError): self.first()
    def test_schema_unknown_objects_and_ambiguity(self):
        for response in [dict(self.value,owner=2),dict(self.value,tags=[3]),dict(self.value,created='tomorrow')]:
            with self.assertRaises((p.PipelineError,ValueError)): p.proposal(response)
        for catalogs in [dict(self.catalogs,tags=[]),dict(self.catalogs,tags=[{'id':9,'name':'Invoice'},{'id':10,'name':'INVOICE'}])]:
            with self.assertRaises(p.PipelineError): p.patch_plan(self.value,self.doc,catalogs)
    def test_null_never_erases_existing_fields(self):
        value=dict(self.value,document_type=None,correspondent=None,created=None,tags=[])
        self.assertEqual(p.patch_plan(value,self.doc,self.catalogs),{'title':self.value['title'],'tags':[2,64]})
    def test_documented_thinking_blocks_do_not_replace_json_validation(self):
        response={'stop_reason':'end_turn','content':[{'type':'thinking','thinking':'not to be persisted'},{'type':'redacted_thinking','data':'opaque'},{'type':'text','text':json.dumps(self.value)}]}
        self.assertEqual(p.parse_message(response),self.value)
        response['content'].append({'type':'text','text':json.dumps(self.value)})
        with self.assertRaises(p.PipelineError): p.parse_message(response)

    def test_model_response_rejects_truncation_tools_and_duplicate_keys(self):
        response={'stop_reason':'end_turn','content':[{'type':'text','text':json.dumps(self.value)}]}
        self.assertEqual(p.parse_message(response),self.value)
        for bad in [dict(response,stop_reason='max_tokens'),dict(response,content=[{'type':'tool_use'}]),dict(response,content=[{'type':'text','text':'{"title":"A","title":"B"}'}])]:
            with self.assertRaises((p.PipelineError,ValueError)): p.parse_message(bad)

if __name__=='__main__': unittest.main()
