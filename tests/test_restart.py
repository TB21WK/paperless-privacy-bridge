"""Explicit restart of blocked steps; synthetic documents only."""
import http.client
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
import bridge as b
import test_gateway as gateway_fixture
import test_native as fixture
from gateway.adapter import Denied,Reply
from native_backend import PUBLIC_CODES
from pipeline import PipelineError


def real_bridge(case):
    """Serve the actual Bridge handler for the synthetic gateway fixture."""
    captured=[];server=b.ThreadingHTTPServer
    class Capture:
        def __init__(self,address,handler):captured.append(handler)
        def serve_forever(self):pass
    client=case.state.live.client;read=Path.read_text
    secret=lambda path,*a,**k:'b'*40 if str(path).startswith('/run/secrets/') else read(path,*a,**k)
    flags={'CLOUD_ENABLED':'true','PAPERLESS_WRITE_ENABLED':'true','NATIVE_ADAPTER_ENABLED':'true','LIVE_ACTIVATION_ID':'8e73a986-5abd-435f-8b27-b02450fac4cf'}
    with patch.dict(os.environ,flags),patch.object(Path,'read_text',secret),patch.object(b,'ThreadingHTTPServer',Capture),patch.object(b.threading,'Thread'):b.serve(case.state,case.api,case.profile)
    case.state.live.client=client
    running=server(('127.0.0.1',0),captured[0]);threading.Thread(target=running.serve_forever,daemon=True).start()
    original=case.transport.request
    def request(target,method,path,headers,body=None):
        if target!='bridge':return original(target,method,path,headers,body)
        connection=http.client.HTTPConnection('127.0.0.1',running.server_port,timeout=10)
        try:
            connection.request(method,path,body=body,headers=headers);answer=connection.getresponse()
            return Reply(answer.status,answer.read(),answer.getheaders())
        finally:connection.close()
    case.transport.request=request
    return running


class RestartTests(unittest.TestCase):
    setUp=fixture.NativeTests.setUp
    tearDown=fixture.NativeTests.tearDown
    approved=fixture.NativeTests.approved
    snapshot=fixture.NativeTests.snapshot

    def refused(self,code,call):
        with self.assertRaises(PipelineError) as caught:call()
        self.assertEqual(str(caught.exception),code)

    def uncertain_save(self):
        receipt=self.approved();changes={'id':900,'title':'Checked'}
        token=self.native.prepare_save(900,'1',receipt,changes)['save_token']
        self.native.claim_save(900,'1',receipt,token,changes);self.native.saved(900,'1',token,False)
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')
        return receipt,token,changes

    def policy(self):return self.native.dispatch('/native/write-policy',{'document_id':900,'actor':'1','snapshot':None})['requires_receipt']

    def test_uncertain_save_blocks_until_user_restarts_then_needs_new_approval(self):
        receipt,token,changes=self.uncertain_save();before=json.dumps(self.api.doc,sort_keys=True)
        self.assertTrue(self.policy())
        for _ in range(2):self.refused('save_uncertain',lambda:self.native.prepare(900,'1'))
        body={'document_id':900,'actor':'1','snapshot':self.snapshot(),'reason':'save_uncertain'}
        self.assertEqual(self.native.dispatch('/native/restart',body),{'restarted':True})
        self.assertEqual(json.dumps(self.api.doc,sort_keys=True),before);self.assertEqual(len(self.client.calls),1)
        self.assertFalse(self.policy()) # Normal editing works again.
        with self.assertRaises(PipelineError):self.native.result(900,'1',receipt)
        with self.assertRaises(PipelineError):self.native.claim_save(900,'1',receipt,token,changes)
        review=self.native.prepare(900,'1');self.assertFalse(review['cached']);self.assertEqual(len(self.client.calls),1)
        self.native.approve(900,'1',review['review_token'],review['text']);self.assertEqual(len(self.client.calls),2)
        actions=[r[0] for r in self.state.db.execute('SELECT action FROM live_events WHERE id=900')]
        self.assertIn('native_save_uncertain',actions);self.assertIn('restarted_by_user_after_native_save_uncertain',actions)

    def test_restart_requires_owner_and_the_shown_state(self):
        self.uncertain_save();row=self.state.live.row(900)
        self.refused('native_actor_mismatch',lambda:self.native.restart(900,'2','save_uncertain'))
        self.refused('restart_state_changed',lambda:self.native.restart(900,'1','cloud_uncertain'))
        for reason in ('still_running','',None):self.refused('invalid_restart',lambda:self.native.restart(900,'1',reason))
        self.assertEqual(self.state.live.row(900),row)

    def test_completed_and_running_steps_need_exactly_their_own_reason(self):
        self.approved()
        for phase,code in (('completed','already_completed'),('completed_verified','already_completed'),('cloud_in_flight','still_running'),('native_save_in_flight','still_running')):
            with self.state.db:self.state.db.execute('UPDATE live_jobs SET phase=? WHERE id=900',(phase,))
            self.refused(code,lambda:self.native.prepare(900,'1'))
            self.refused('restart_state_changed',lambda:self.native.restart(900,'1','save_uncertain'))
            if code=='still_running':self.refused('restart_state_changed',lambda:self.native.restart(900,'1','already_completed'))

    def save(self,actor,title):
        review=self.native.prepare(900,actor);receipt=self.native.approve(900,actor,review['review_token'],review['text'])['receipt']
        changes={'id':900,'title':title};token=self.native.prepare_save(900,actor,receipt,changes)['save_token']
        self.native.claim_save(900,actor,receipt,token,changes);self.api.doc['title']=title
        self.assertTrue(self.native.saved(900,actor,token,True)['verified']);return receipt

    def test_second_proposal_runs_the_whole_flow_again_only_on_request(self):
        old=self.save('1','First');before=json.dumps(self.api.doc,sort_keys=True)
        for _ in range(2):self.refused('already_completed',lambda:self.native.prepare(900,'1'))
        self.assertEqual(len(self.client.calls),1)
        self.native.restart(900,'1','already_completed')
        self.assertEqual(json.dumps(self.api.doc,sort_keys=True),before);self.assertEqual(len(self.client.calls),1)
        self.assertFalse(self.policy()) # Cancelling now still allows normal editing.
        with self.assertRaises(PipelineError):self.native.result(900,'1',old)
        self.save('1','Second');self.assertEqual(len(self.client.calls),2)
        self.assertEqual(self.state.live.row(900)[4],'') # Text removed once more.
        actions=[r[0] for r in self.state.db.execute('SELECT action FROM live_events WHERE id=900')]
        self.assertEqual(actions.count('native_save_verified'),2);self.assertIn('restarted_by_user_after_completed',actions)

    def test_finished_document_may_be_continued_by_another_editor(self):
        self.save('1','First')
        self.refused('already_completed',lambda:self.native.prepare(900,'2'))
        self.native.restart(900,'2','already_completed')
        self.refused('native_actor_mismatch',lambda:self.native.prepare(900,'1'))
        self.save('2','Second');self.assertEqual(self.state.live.native_owner(900),'2')

    def test_step_finished_in_the_old_interface_can_be_continued(self):
        with self.state.db:self.state.db.execute("UPDATE live_jobs SET phase='completed',text='' WHERE id=900")
        self.assertIsNone(self.state.live.native_owner(900))
        self.native.restart(900,'1','already_completed');self.assertTrue(self.native.prepare(900,'1')['text'])

    def test_uncertain_cloud_call_is_never_repeated_by_itself(self):
        self.native.prepare(900,'1')
        with self.state.db:self.state.db.execute("UPDATE live_jobs SET phase='cloud_uncertain' WHERE id=900")
        self.refused('cloud_uncertain',lambda:self.native.prepare(900,'1'))
        self.native.restart(900,'1','cloud_uncertain');self.native.prepare(900,'1');self.assertEqual(self.client.calls,[])

    def test_changed_document_refreshes_unsent_draft_but_not_a_received_proposal(self):
        self.native.prepare(900,'1');self.api.doc['title']='Edited by hand'
        self.assertFalse(self.native.prepare(900,'1')['cached'])
        self.approved();self.api.doc['title']='Edited again'
        self.refused('review_outdated',lambda:self.native.prepare(900,'1'))
        self.assertEqual(self.state.live.row(900)[1],'metadata_review')
        self.native.restart(900,'1','review_outdated');self.assertEqual(self.state.live.row(900)[1],'text_review')

    def test_unreadable_page_keeps_the_blocked_state(self):
        self.uncertain_save();row=self.state.live.row(900)
        self.api.first_page_text=lambda i:''
        with self.assertRaises(PipelineError):self.native.restart(900,'1','save_uncertain')
        self.assertEqual(self.state.live.row(900),row)


class RestartGatewayTests(unittest.TestCase):
    call=gateway_fixture.GatewayTests.call
    setUp=gateway_fixture.GatewayTests.setUp
    tearDown=gateway_fixture.GatewayTests.tearDown
    URL='/api/documents/900/privacy_review/'

    def test_restart_through_gateway_needs_csrf_and_makes_no_external_write(self):
        self.call('GET',self.URL)
        with self.state.db:self.state.db.execute("UPDATE live_jobs SET phase='native_save_uncertain' WHERE id=900")
        with self.assertRaises(Denied) as caught:self.call('POST',self.URL,{'restart':'save_uncertain'},{'X-CSRFToken':'d'*32})
        self.assertEqual(caught.exception.code,'csrf');self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')
        self.assertEqual(json.loads(self.call('POST',self.URL,{'restart':'save_uncertain'}).body),{'restarted':True})
        self.assertEqual(json.loads(self.call('GET',self.URL).body)['cached'],False)
        self.assertEqual((self.model_calls,self.transport.writes),(0,[]))

    def test_real_bridge_handler_names_the_blocked_step(self):
        running=real_bridge(self)
        try:
            self.call('GET',self.URL)
            for phase,code in (('native_save_uncertain','save_uncertain'),('cloud_uncertain','cloud_uncertain'),('completed','already_completed')):
                with self.state.db:self.state.db.execute('UPDATE live_jobs SET phase=? WHERE id=900',(phase,))
                with self.assertRaises(Denied) as caught:self.call('GET',self.URL)
                self.assertEqual((caught.exception.status,caught.exception.code),(409,code))
            self.assertEqual(self.model_calls,0)
        finally:running.shutdown();running.server_close()

    def test_every_public_reason_is_named_and_others_stay_hidden(self):
        for code in (*PUBLIC_CODES,'native_actor_mismatch'):
            self.transport.request=lambda target,*a,c=code:Reply.json({'error':c},423)
            with self.assertRaises(Denied) as caught:self.gateway.bridge('prepare',900,'7')
            self.assertEqual(caught.exception.code,code if code in PUBLIC_CODES else 'bridge_operation')


if __name__=='__main__':unittest.main()
