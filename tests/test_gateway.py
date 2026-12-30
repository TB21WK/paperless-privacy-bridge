"""Independent adapter against real Bridge guards and synthetic REST fixtures."""
import copy
import datetime as dt
import email.utils
import json
from pathlib import Path
import sys
import tempfile
import http.client
import shutil
import socket
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
import bridge as b
from live import Policy,Workflow
from native_backend import NativeBackend, PUBLIC_CODES
from pipeline import PipelineError
from gateway.adapter import Gateway,Reply,Denied,Transport,decode,CSRF_CHARS
from gateway.server import ASSETS,PDFJS,Server,handler_for


class FixtureTransport:
    def __init__(self, native, api):
        self.native,self.api=native,api
        self.calls=[];self.writes=[];self.fail_tags=False
        self.user_change=True;self.technical_change=True;self.global_change=True
        self.api_incompatible=False;self.concurrent_tag=False;self.ai=True
        self.technical_put=True
        self.extra_tags=[]
        self.superuser=True
        self.editing_settings={'auto_suggest':True,'suggestion_source':'ml','unrelated':'preserved'}
        self.workflows=[];self.workflow_removes=[]

    def reply(self,value,status=200):
        result=Reply.json(value,status)
        result.headers.append(('Date',email.utils.format_datetime(dt.datetime.now(dt.timezone.utc),usegmt=True)))
        return result

    def request(self,target,method,path,headers,body=None):
        payload=json.loads(body) if body is not None else None
        self.calls.append((target,method,path,copy.deepcopy(payload),dict(headers)))
        if target=='bridge':
            try:return self.reply(self.native.dispatch(path,payload))
            except PipelineError as error:
                if str(error) in PUBLIC_CODES:return self.reply({'error':str(error)},423) # As in bridge.py.
                return self.reply({'error':'synthetic_guard_rejection'},409)
            except Exception:return self.reply({'error':'synthetic_guard_rejection'},409)
        assert headers.get('Accept') in ('application/json; version=10','application/json; version=11','application/json')
        technical=headers.get('Authorization')=='Token '+'t'*40
        if not technical:
            authorization=headers.get('Authorization')
            if authorization and authorization!='Token '+'u'*40:
                return self.reply({'detail':'Synthetic unauthenticated token'},401)
            if not authorization and 'sessionid=synthetic' not in headers.get('Cookie',''):
                return self.reply({'detail':'Synthetic unauthenticated session'},401)
        route=path.split('?',1)[0]
        if route=='/api/ui_settings/':
            roles=['view_document']+(['change_document'] if self.global_change or technical else [])
            return self.reply({'user':{'id':9 if technical else 7,'username':'paperless-ai' if technical else 'synthetic-user','is_superuser':self.superuser and not technical},'permissions':roles,'settings':{'ai_enabled':self.ai,'document_editing':copy.deepcopy(self.editing_settings),'future_ui_setting':{'preserved':True}}})
        if route=='/api/documents/'+str(self.api.doc['id'])+'/':
            if method=='OPTIONS':
                return self.reply({'actions':{'PUT':{'title':{'type':'string'}}} if self.technical_put else {}})
            if method=='PATCH':
                self.writes.append(('PATCH',payload))
                self.api.doc.update(payload)
                if self.concurrent_tag:self.api.doc['tags'].append(93)
                self.api.doc['tags']=[v for v in self.api.doc['tags'] if v not in self.workflow_removes]
            value=copy.deepcopy(self.api.doc)
            value['user_can_change']=self.technical_change if technical else self.user_change
            value['root_document']=None
            if self.api_incompatible:value.pop('user_can_change')
            return self.reply(value)
        if path=='/api/documents/bulk_edit/':
            if self.fail_tags:return self.reply({'error':'synthetic_bulk_failure'},500)
            assert payload['documents']==[900] and payload['method']=='modify_tags'
            assert payload['parameters']['remove_tags']==[]
            self.writes.append(('ADD_TAGS',payload['parameters']['add_tags']))
            self.api.doc['tags']=sorted(set(self.api.doc['tags'])|set(payload['parameters']['add_tags']))
            return self.reply({'result':'OK'})
        catalogs={'tags':[{'id':64,'name':'KI-Eingang','parent':None},{'id':91,'name':'Invoice','parent':None},{'id':92,'name':'IT','parent':91}],
                  'correspondents':[{'id':6,'name':'Synthetic Issuer'}],
                  'document_types':[{'id':4,'name':'Invoice'}],'workflows':self.workflows}
        catalogs['tags'].extend(self.extra_tags)
        kind=path.split('/')[2]
        if kind in catalogs:return self.reply({'count':len(catalogs[kind]),'next':None,'results':catalogs[kind]})
        raise AssertionError('unexpected_fixture_endpoint')


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=b.State(self.tmp.name)
        now=dt.datetime.now(dt.timezone.utc);past=now-dt.timedelta(hours=1)
        class API:
            base='http://PaperlessNGX:8000';server_time=past;doc=None
            def first_page_text(self,i):return self.doc['content']
            def documents(self):return [self.doc] if self.doc else [{'id':703,'added':'2020-01-01T00:00:00Z','tags':[64],'content':'Old synthetic fixture'}]
        self.api=API();original_datetime=dt.datetime
        class Clock(original_datetime):
            @classmethod
            def now(cls,tz=None):return past
        with patch('bridge.dt.datetime',Clock):
            self.state.baseline(self.api,64)
            self.state.live=Workflow(self.state,self.api,Policy(True,True,'8e73a986-5abd-435f-8b27-b02450fac4cf'))
        self.api.doc={'id':900,'added':(now-dt.timedelta(minutes=5)).isoformat(),
                      'modified':now.isoformat(),'content':'Synthetic invoice. Issue date 2026-10-14.',
                      'title':'Synthetic original','tags':[64,77],'document_type':None,
                      'correspondent':None,'created':'2026-09-01','owner':7,'permissions':None}
        self.model_calls=0
        outer=self
        class Client:
            keys=type('Keys',(),{'active':lambda _:('nas',Path('/dev/null'))})()
            def check_key(self,key,model):return 'valid'
            def key_ready(self):return True
            def cloud(self,text,*request):
                outer.model_calls+=1
                return {'title':'Synthetic invoice title','tags':['Invoice','New synthetic tag'],
                        'document_type':'Invoice','correspondent':'Synthetic Issuer','created':'2026-10-14'}
            def patch(self,*args):raise AssertionError('service_account_write_forbidden')
        self.state.live.client=Client()
        self.profile={'people':[{'id':name,'values':['Fictional '+name],'reviewed_categories':sorted(b.CATEGORIES)} for name in b.DEFAULT_PEOPLE]}
        self.native=NativeBackend(self.state,self.api,self.profile,b.redact,b.profile_complete,b.profile_revision)
        self.transport=FixtureTransport(self.native,self.api)
        self.gateway=Gateway(self.transport,public_origins=['http://privacy.test'],technical_key=lambda:'t'*40,bridge_key=lambda:'b'*40)
        self.headers={'Host':'privacy.test','Origin':'http://privacy.test','Cookie':'sessionid=synthetic; csrftoken='+'c'*32,'X-CSRFToken':'c'*32}

    def tearDown(self):
        self.state.db.close();self.state.lock.close();self.tmp.cleanup()

    def call(self,method,path,value=None,extra=None):
        headers={**self.headers,**(extra or {})}
        return self.gateway.handle(method,path,headers,json.dumps(value).encode() if value is not None else b'')

    def prepare(self):return json.loads(self.call('GET','/api/documents/900/privacy_review/').body)

    def approve(self):
        prepared=self.prepare()
        return json.loads(self.call('POST','/api/documents/900/privacy_review/',{'review_token':prepared['review_token'],'text':prepared['text']}).body)['receipt']

    def save_ready(self,changes=None):
        receipt=self.approve()
        changes=changes or {'id':900,'title':'Reviewed title','tags':[91],'created':'2026-10-14','document_type':4,'correspondent':6,'remove_inbox_tags':True}
        value=json.loads(self.call('POST','/api/documents/900/privacy_save_review/',{'receipt':receipt,'changes':changes}).body)
        return receipt,value

    def test_manual_follow_up_uses_normal_paperless_version_and_user_permissions(self):
        receipt,ready=self.save_ready()
        self.call('PATCH','/api/documents/900/?version=900',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        count=self.model_calls
        reply=self.call('PATCH','/api/documents/900/?version=900',{'id':900,'content':'Synthetic user OCR edit','remove_inbox_tags':False},{'X-Privacy-Manual-After-AI':'1'})
        self.assertEqual(reply.status,200);self.assertEqual(self.api.doc['content'],'Synthetic user OCR edit')
        self.assertEqual(self.transport.calls[-1][2],'/api/documents/900/?version=900')
        self.assertNotIn('X-Privacy-Manual-After-AI',self.transport.calls[-1][4])
        self.assertEqual(self.model_calls,count)

    def test_manual_follow_up_cannot_skip_pending_ai_approval(self):
        self.approve()
        with self.assertRaises(Denied):self.call('PATCH','/api/documents/900/',{'id':900,'content':'Synthetic manual edit'},{'X-Privacy-Manual-After-AI':'1'})
        self.assertEqual(self.transport.writes,[])

    def test_manual_follow_up_without_completed_ai_context_is_rejected(self):
        with self.assertRaises(Denied) as caught:self.call('PATCH','/api/documents/900/',{'id':900,'content':'Synthetic manual edit'},{'X-Privacy-Manual-After-AI':'1'})
        self.assertEqual(caught.exception.code,'manual_save_context');self.assertEqual(self.transport.writes,[])

    def test_failed_manual_follow_up_reports_partial_save_without_retry(self):
        receipt,ready=self.save_ready()
        self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        original=self.transport.request;before=len(self.transport.writes)
        def reject(target,method,path,headers,body=None):
            if target=='paperless' and method=='PATCH':return self.transport.reply({'content':['SYNTHETIC ERROR VALUE MUST NOT BE EXPOSED']},400)
            return original(target,method,path,headers,body)
        self.transport.request=reject
        reply=self.call('PATCH','/api/documents/900/',{'id':900,'content':'Synthetic manual edit'},{'X-Privacy-Manual-After-AI':'1'})
        self.assertEqual(reply.status,400);self.assertEqual(json.loads(reply.body)['privacy_stage'],'manual-save')
        self.assertNotIn(b'SYNTHETIC ERROR VALUE',reply.body)
        self.assertEqual(len(self.transport.writes),before);self.assertEqual(self.state.live.row(900)[1],'completed')

    def test_user_settings_disable_automatic_generation_without_changing_saved_config(self):
        settings=json.loads(self.call('GET','/api/ui_settings/').body)['settings']
        self.assertFalse(settings['document_editing']['auto_suggest'])
        self.assertEqual(settings['document_editing']['suggestion_source'],'ai')
        self.assertEqual(settings['document_editing']['unrelated'],'preserved')
        self.assertEqual(self.transport.editing_settings['suggestion_source'],'ml')
        self.assertEqual(self.model_calls,0);self.assertEqual(self.transport.writes,[])

    def test_proposals_do_not_depend_on_the_ai_built_into_paperless(self):
        for own,state in ((True,'on'),(False,'off')):
            self.transport.ai=own;reply=self.call('GET','/api/ui_settings/')
            self.assertIs(json.loads(reply.body)['settings']['ai_enabled'],True)
            self.assertEqual(dict(reply.headers)['X-Privacy-Paperless-AI'],state)
        self.assertTrue(self.prepare()['review_token'])
        with self.assertRaises(Denied) as denied:self.call('GET','/api/documents/900/ai_suggestions/')
        self.assertEqual(denied.exception.code,'receipt')
        self.assertEqual(self.model_calls,0);self.assertEqual(self.transport.writes,[])

    def test_remember_selection_is_local_admin_and_csrf_guarded(self):
        prepared=self.prepare()
        self.assertTrue(prepared['can_remember_exclusions'])
        payload={'review_token':prepared['review_token'],'text':prepared['text'],'value':'Synthetic invoice'}
        for extra in ({'X-CSRFToken':'x'*32},{'Origin':'http://foreign.test'}):
            with self.assertRaises(Denied):self.call('POST','/api/documents/900/privacy_exclusion/',payload,extra)
        self.transport.superuser=False
        with self.assertRaises(Denied) as denied:self.call('POST','/api/documents/900/privacy_exclusion/',payload)
        self.assertEqual(denied.exception.status,403)
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],0)
        self.transport.superuser=True
        value=json.loads(self.call('POST','/api/documents/900/privacy_exclusion/',payload).body)
        self.assertNotIn('Synthetic invoice',value['text'])
        self.assertEqual(self.model_calls,0);self.assertEqual(self.transport.writes,[])
        self.assertNotEqual(value['review_token'],prepared['review_token'])

    def test_correspondent_format_matching_is_unique_and_not_fuzzy(self):
        values=[{'id':1,'name':'Example, Corporation'}]
        self.assertEqual(Gateway.resolve(['EXAMPLE Corporation'],values),([1],[]))
        self.assertEqual(Gateway.resolve(['Example Different Corporation'],values),([],['Example Different Corporation']))
        values.append({'id':2,'name':'Example-Corporation'})
        self.assertEqual(Gateway.resolve(['Example Corporation'],values),([],['Example Corporation']))

    def test_future_frontend_version_and_settings_are_not_downgraded(self):
        reply=self.call('GET','/api/ui_settings/',extra={'Accept':'application/json; version=11'})
        self.assertEqual(json.loads(reply.body)['settings']['future_ui_setting'],{'preserved':True})
        self.assertEqual(self.transport.calls[-1][4]['Accept'],'application/json; version=11')

    def test_ordinary_edit_preserves_frontend_version_and_selected_document_version(self):
        self.call('PATCH','/api/documents/900/?version=123',{'content':'Synthetic manual version edit'},
                  {'Accept':'application/json; version=11'})
        self.assertEqual(self.transport.calls[-1][2],'/api/documents/900/?version=123')
        self.assertEqual(self.transport.calls[-1][4]['Accept'],'application/json; version=11')

    def test_open_and_cancel_are_local_only(self):
        self.prepare()
        self.assertEqual(self.model_calls,0);self.assertEqual(self.transport.writes,[])

    def test_direct_proposal_request_without_receipt_never_reaches_stock_classifier(self):
        with self.assertRaises(Denied) as caught:self.call('GET','/api/documents/900/ai_suggestions/')
        self.assertEqual(caught.exception.status,428)
        self.assertEqual(self.model_calls,0)
        self.assertFalse(any('/ai_suggestions' in c[2] for c in self.transport.calls))

    def test_exactly_one_approved_model_call_returns_all_native_fields(self):
        receipt=self.approve();value=json.loads(self.call('GET','/api/documents/900/ai_suggestions/',extra={'X-Privacy-Receipt':receipt}).body)
        self.assertEqual(value['title'],'Synthetic invoice title')
        self.assertEqual(value['tags'],[91]);self.assertEqual(value['suggested_tags'],['New synthetic tag'])
        self.assertEqual(value['correspondents'],[6]);self.assertEqual(value['document_types'],[4])
        self.assertEqual(value['dates'],['2026-10-14']);self.assertEqual(self.model_calls,1)
        self.assertEqual(self.transport.writes,[])

    def test_cached_result_does_not_repeat_model(self):
        self.approve();value=self.prepare()
        self.assertTrue(value['cached']);self.assertEqual(value['text'],'')
        self.assertEqual(self.model_calls,1)

    def test_two_stage_save_preserves_existing_tags_owner_and_content(self):
        receipt,ready=self.save_ready();original=copy.deepcopy(self.api.doc)
        self.assertEqual(ready['changes']['tags'],[64,77,91])
        self.assertEqual(self.transport.writes,[])
        response=self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertEqual(response.status,200);self.assertEqual(self.api.doc['tags'],[64,77,91])
        self.assertEqual(self.api.doc['owner'],original['owner']);self.assertEqual(self.api.doc['content'],original['content'])
        self.assertNotIn('tags',self.transport.writes[0][1])
        self.assertEqual(self.transport.writes[1],('ADD_TAGS',[91]))
        self.assertEqual(self.state.live.row(900)[1],'completed')
        self.assertEqual(self.model_calls,1)

    def test_replaying_consumed_save_does_not_write_twice(self):
        receipt,ready=self.save_ready();extra={'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']}
        self.call('PATCH','/api/documents/900/',ready['changes'],extra)
        count=len(self.transport.writes)
        with self.assertRaises(Denied):self.call('PATCH','/api/documents/900/',ready['changes'],extra)
        self.assertEqual(len(self.transport.writes),count)

    def test_failed_second_write_is_uncertain_and_never_automatically_repeated(self):
        receipt,ready=self.save_ready();self.transport.fail_tags=True
        extra={'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']}
        with self.assertRaises(Denied) as caught:self.call('PATCH','/api/documents/900/',ready['changes'],extra)
        self.assertEqual(caught.exception.status,409)
        self.assertEqual(self.api.doc['title'],'Reviewed title')
        self.assertEqual(self.api.doc['tags'],[64,77])
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')
        with self.assertRaises(Denied):self.call('PATCH','/api/documents/900/',ready['changes'],extra)
        self.assertEqual(len(self.transport.writes),1)

    def test_concurrent_additional_tag_is_not_removed(self):
        receipt,ready=self.save_ready();self.transport.concurrent_tag=True
        with self.assertRaises(Denied):
            self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertTrue({64,77,91,93}<=set(self.api.doc['tags']))
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')

    def test_existing_workflow_tag_removal_is_visible_and_verified_without_repeating_write(self):
        self.transport.workflows=[{'id':2,'name':'Synthetic workflow','enabled':True,'triggers':[{'type':3}],'actions':[{'type':2,'remove_tags':[77,64],'remove_all_tags':False}]}]
        receipt,ready=self.save_ready()
        self.assertTrue(any(v['label']=='Bestehende Workflows dürfen entfernen' for v in ready['preview']))
        self.transport.workflow_removes=[77]
        self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertEqual(self.state.live.row(900)[1],'completed')
        self.assertIn(64,self.api.doc['tags']);self.assertNotIn(77,self.api.doc['tags'])
        self.assertEqual(len([w for w in self.transport.writes if w[0]=='PATCH']),1)

    def test_unapproved_workflow_tag_removal_and_input_tag_removal_remain_uncertain(self):
        self.transport.workflows=[{'id':2,'name':'Synthetic disabled workflow','enabled':False,'triggers':[{'type':3}],'actions':[{'type':2,'remove_tags':[77,64]}]}]
        receipt,ready=self.save_ready();self.transport.workflow_removes=[77]
        with self.assertRaises(Denied):self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')

    def test_active_workflow_cannot_authorize_removing_ki_input_tag(self):
        self.transport.workflows=[{'id':2,'name':'Synthetic workflow','enabled':True,'triggers':[{'type':3}],'actions':[{'type':2,'remove_tags':[64,77],'remove_all_tags':False}]}]
        receipt,ready=self.save_ready();self.transport.workflow_removes=[64,77]
        with self.assertRaises(Denied):self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')

    def test_no_workflow_permission_keeps_strict_checks_without_new_permissions(self):
        self.transport.superuser=False
        receipt,ready=self.save_ready()
        self.assertFalse(any('/api/workflows/' in call[2] for call in self.transport.calls))

    def test_changed_source_prevents_write(self):
        receipt,ready=self.save_ready();self.api.doc['content']='Changed synthetic content'
        with self.assertRaises(Denied):
            self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertEqual(self.transport.writes,[])

    def test_save_without_second_token_is_blocked(self):
        receipt=self.approve()
        with self.assertRaises(Denied) as caught:self.call('PATCH','/api/documents/900/',{'id':900,'title':'Unapproved'},{'X-Privacy-Receipt':receipt})
        self.assertEqual(caught.exception.status,428);self.assertEqual(self.transport.writes,[])

    def test_pending_proposal_survives_lost_browser_receipt(self):
        self.approve()
        with self.assertRaises(Denied) as caught:self.call('PATCH','/api/documents/900/',{'title':'Unapproved'})
        self.assertEqual(caught.exception.status,428);self.assertEqual(self.transport.writes,[])

    def test_ordinary_manual_edit_is_allowed_before_approval(self):
        self.prepare()
        self.call('PATCH','/api/documents/900/',{'title':'Manual title'})
        self.assertEqual(self.api.doc['title'],'Manual title');self.assertEqual(self.model_calls,0)

    def test_forged_actor_cannot_be_supplied_in_browser_body(self):
        prepared=self.prepare()
        with self.assertRaises(Denied):
            self.call('POST','/api/documents/900/privacy_review/',{'actor':'9','review_token':prepared['review_token'],'text':prepared['text']})
        self.assertEqual(self.model_calls,0)

    def test_foreign_origin_or_host_performs_no_internal_requests(self):
        for extra in ({'Origin':'http://foreign.test'},{'Host':'foreign.test'}):
            with self.assertRaises(Denied):self.call('GET','/api/documents/900/privacy_review/',extra=extra)
        self.assertEqual(self.transport.calls,[])

    def test_wrong_csrf_never_dispatches_approval(self):
        prepared=self.prepare()
        with self.assertRaises(Denied) as caught:
            self.call('POST','/api/documents/900/privacy_review/',{'review_token':prepared['review_token'],'text':prepared['text']},{'X-CSRFToken':'x'*32})
        self.assertEqual(caught.exception.status,403);self.assertEqual(self.model_calls,0)

    def test_masked_django_csrf_is_accepted(self):
        mask='a'*32;secret='c'*32
        token=mask+''.join(CSRF_CHARS[(CSRF_CHARS.index(s)+CSRF_CHARS.index(m))%len(CSRF_CHARS)] for s,m in zip(secret,mask))
        prepared=self.prepare()
        self.call('POST','/api/documents/900/privacy_review/',{'review_token':prepared['review_token'],'text':prepared['text']},{'X-CSRFToken':token})
        self.assertEqual(self.model_calls,1)

    def test_missing_csrf_cookie_is_created_on_review_get(self):
        response=self.call('GET','/api/documents/900/privacy_review/',extra={'Cookie':'sessionid=synthetic'})
        self.assertEqual(len(json.loads(response.body)['csrf_token']),32)
        self.assertTrue(any(k=='Set-Cookie' and 'SameSite=Lax' in v for k,v in response.headers))

    def test_invalid_token_cannot_borrow_browser_session_to_skip_csrf(self):
        prepared=self.prepare()
        with self.assertRaises(Denied) as caught:
            self.call('POST','/api/documents/900/privacy_review/',{'review_token':prepared['review_token'],'text':prepared['text']},
                      {'Authorization':'Token '+'x'*40,'X-CSRFToken':'wrong'})
        self.assertEqual(caught.exception.status,401)
        self.assertEqual(self.model_calls,0)
        last=next(c for c in reversed(self.transport.calls) if c[0]=='paperless')
        self.assertNotIn('Cookie',last[4])

    def test_verified_explicit_token_works_without_session_or_csrf_cookie(self):
        extra={'Authorization':'Token '+'u'*40,'Cookie':''}
        prepared=json.loads(self.call('GET','/api/documents/900/privacy_review/',extra=extra).body)
        self.call('POST','/api/documents/900/privacy_review/',{'review_token':prepared['review_token'],'text':prepared['text']},extra)
        self.assertEqual(self.model_calls,1)

    def test_user_and_technical_permissions_are_both_required(self):
        for key in ('user_change','technical_change','global_change'):
            with self.subTest(key=key):
                setattr(self.transport,key,False)
                with self.assertRaises(Denied):self.prepare()
                setattr(self.transport,key,True)
        self.assertEqual(self.model_calls,0)

    def test_api_contract_change_blocks_instead_of_falling_back(self):
        self.transport.api_incompatible=True
        with self.assertRaises(Denied) as caught:self.prepare()
        self.assertEqual(caught.exception.status,503);self.assertEqual(self.model_calls,0)

    def test_technical_global_update_permission_is_checked_without_ui_settings_access(self):
        self.transport.technical_put=False
        with self.assertRaises(Denied):self.prepare()
        self.assertEqual(self.model_calls,0)
        self.assertFalse(any(c[2]=='/api/ui_settings/' and c[4].get('Authorization')=='Token '+'t'*40 for c in self.transport.calls))

    def test_owner_permissions_content_and_arbitrary_fields_are_not_ai_writable(self):
        receipt=self.approve()
        for field,value in [('owner',9),('permissions',{}),('content','Replacement'),('storage_path',4)]:
            with self.subTest(field=field),self.assertRaises(Denied):
                self.call('POST','/api/documents/900/privacy_save_review/',{'receipt':receipt,'changes':{'id':900,field:value}})
        self.assertEqual(self.transport.writes,[])

    def test_unknown_metadata_id_is_not_saved(self):
        receipt=self.approve()
        with self.assertRaises(Denied):
            self.call('POST','/api/documents/900/privacy_save_review/',{'receipt':receipt,'changes':{'id':900,'correspondent':9999}})
        self.assertEqual(self.transport.writes,[])

    def test_parent_tags_are_included_before_approval(self):
        receipt,ready=self.save_ready({'id':900,'tags':[92]})
        self.assertEqual(ready['changes']['tags'],[64,77,91,92])

    def test_two_children_may_share_the_same_parent(self):
        self.transport.extra_tags=[{'id':94,'name':'Software','parent':91}]
        _,ready=self.save_ready({'id':900,'tags':[92,94]})
        self.assertEqual(ready['changes']['tags'],[64,77,91,92,94])

    def test_manual_request_does_not_require_input_tag_or_mutate_tags(self):
        self.api.doc['tags']=[77]
        prepared=self.prepare()
        self.assertTrue(prepared['text']);self.assertEqual(self.model_calls,0)
        self.assertEqual(self.api.doc['tags'],[77])
        self.assertEqual(self.transport.writes,[])

    def test_any_old_document_opens_but_keeps_technical_access_checks(self):
        self.api.doc.update(id=1,added='2020-01-01T00:00:00Z',tags=[])
        self.transport.technical_change=False
        with self.assertRaises(Denied) as caught:self.call('GET','/api/documents/1/privacy_review/')
        self.assertEqual(caught.exception.code,'technical_access')
        self.assertEqual(self.transport.writes,[])
        self.transport.technical_change=True
        review=json.loads(self.call('GET','/api/documents/1/privacy_review/').body)
        self.assertTrue(review['text']);self.assertEqual(self.model_calls,0)
        self.assertEqual(self.api.doc['tags'],[])

    def test_unknown_or_different_http_method_cannot_reach_original_model(self):
        for method,path in [('POST','/api/documents/900/ai_suggestions/'),('GET','/api/documents/900/unknown_ai/')]:
            with self.assertRaises(Denied):self.call(method,path)
        self.assertEqual(self.transport.calls,[])

    def test_redirect_or_external_destination_is_never_allowed(self):
        for url in ('http://example.com:8000','https://PaperlessNGX:8000','http://user:pass@PaperlessNGX:8000','http://PaperlessNGX:8000/other'):
            with self.assertRaises(ValueError):Transport(paperless=url)

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(Denied):decode(b'{"text":"one","text":"two"}')


class GatewayHttpTests(unittest.TestCase):
    def setUp(self):
        GatewayTests.setUp(self)
        self.server=Server(('127.0.0.1',0),handler_for(self.gateway))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.client=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)

    def tearDown(self):
        self.client.close();self.server.shutdown();self.server.server_close();self.thread.join()
        GatewayTests.tearDown(self)

    def test_authenticated_review_get_over_http_is_local_only(self):
        self.client.request('GET','/api/documents/900/privacy_review/',headers=self.headers)
        response=self.client.getresponse();value=json.loads(response.read())
        self.assertEqual(response.status,200);self.assertEqual(len(value['review_token']),43)
        self.assertEqual(self.model_calls,0);self.assertEqual(self.transport.writes,[])

    def test_page_assets_are_complete_local_and_only_the_library_is_cached(self):
        native=Path(__file__).resolve().parents[1]/'native'
        module=(native/'original.mjs').read_text()
        self.assertIn("'"+PDFJS+"'",module);self.assertNotRegex(module,r'https?://')
        dockerfile=(native.parent/'gateway/Dockerfile').read_text()
        with tempfile.TemporaryDirectory() as folder:
            assets=Path(folder)/'assets';shutil.copytree(native,assets)
            with patch('gateway.server.__file__',str(Path(folder)/'server.py')):
                for path,(name,kind) in ASSETS.items():
                    self.assertIn('native/pdfjs/' if name.startswith('pdfjs/') else 'native/'+name,dockerfile)
                    self.client.request('GET',path);response=self.client.getresponse();body=response.read()
                    self.assertEqual((response.status,response.getheader('Content-Type')),(200,kind));self.assertEqual(body,(native/name).read_bytes())
                    self.assertEqual('immutable' in response.getheader('Cache-Control'),name.startswith('pdfjs/'))

    def test_duplicate_host_header_rejected_before_auth_or_model(self):
        with socket.create_connection(('127.0.0.1',self.server.server_port),timeout=3) as sock:
            sock.sendall(b'GET /api/documents/900/privacy_review/ HTTP/1.1\r\nHost: privacy.test\r\nHost: foreign.test\r\nConnection: close\r\n\r\n')
            result=sock.makefile('rb').read()
        self.assertIn(b'400 Bad Request',result);self.assertEqual(self.transport.calls,[])

    def test_oversize_body_rejected_without_reading_or_dispatch(self):
        with socket.create_connection(('127.0.0.1',self.server.server_port),timeout=3) as sock:
            sock.sendall(b'POST /api/documents/900/privacy_review/ HTTP/1.1\r\nHost: privacy.test\r\nContent-Length: 2000001\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n')
            result=sock.makefile('rb').read()
        self.assertIn(b'HTTP/1.1 413 ',result);self.assertEqual(self.transport.calls,[])

    def test_non_json_content_type_rejected_before_dispatch(self):
        self.client.request('POST','/api/documents/900/privacy_review/',body=b'{}',headers={**self.headers,'Content-Type':'application/json-evil'})
        response=self.client.getresponse();response.read()
        self.assertEqual(response.status,415);self.assertEqual(self.transport.calls,[])

    def test_internal_error_details_never_appear_in_response(self):
        with patch.object(self.transport,'request',side_effect=RuntimeError('sensitive-marker-not-allowed')):
            self.client.request('GET','/api/documents/900/privacy_review/',headers=self.headers)
            response=self.client.getresponse();body=response.read()
        self.assertEqual(response.status,503);self.assertNotIn(b'sensitive-marker',body)


if __name__=='__main__':unittest.main()
