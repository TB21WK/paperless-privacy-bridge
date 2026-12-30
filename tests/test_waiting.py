"""Slow network steps must not block ordinary saving; synthetic only."""
import copy
import threading
import time
import unittest
import urllib.parse
from unittest.mock import patch

import bridge as b
from gateway.adapter import Gateway,Reply
from pipeline import PipelineError
import test_native as fixture


class WaitingTests(unittest.TestCase):
    setUp=fixture.NativeTests.setUp
    tearDown=fixture.NativeTests.tearDown
    snapshot=fixture.NativeTests.snapshot

    def accept_new_documents(self):
        """Move only the synthetic cutoff; the fixture lacks the row of 900."""
        value=b.json.loads(self.state.meta()['manifest']);value['cutoff']='2020-01-01T00:00:00+00:00'
        manifest=b.json.dumps(value,sort_keys=True)
        with self.state.db:
            self.state.db.executemany('UPDATE meta SET value=? WHERE key=?',[(manifest,'manifest'),(b.hashlib.sha256(manifest.encode()).hexdigest(),'sha256')])
            self.state.db.execute("INSERT OR IGNORE INTO documents(id,status) VALUES (900,'needs_local_review')")

    def policy_while(self,target,name,run,result):
        """Hold one network call open and ask the question behind every save."""
        reached=threading.Event();release=threading.Event();outcome=[]
        def slow(*args):
            reached.set();release.wait(10);return result(*args)
        def work():
            try:outcome.append(run())
            except Exception as error:outcome.append(error)
        with patch.object(target,name,slow):
            worker=threading.Thread(target=work);worker.start()
            try:
                self.assertTrue(reached.wait(5));answered=[]
                asking=threading.Thread(target=lambda:answered.append(self.native.dispatch('/native/write-policy',{'document_id':900,'actor':'1','snapshot':None})),daemon=True)
                asking.start();asking.join(3);self.assertTrue(answered,'ordinary save had to wait')
                during=self.state.live.row(900)[1]
            finally:release.set();worker.join(10)
        return answered[0],during,outcome[0]

    def test_save_question_is_answered_during_poll(self):
        for name in ('new_documents','document','first_page_text'):
            with self.subTest(name=name):
                self.state.retries.clear()
                doc=dict(copy.deepcopy(self.api.doc),id=901+len(self.api.docs));self.api.docs.append(doc)
                doc['added']=self.api.server_time.isoformat()
                self.accept_new_documents()
                self.policy_while(self.api,name,lambda:self.state.poll(self.api,self.profile),getattr(self.api,name))
                self.assertEqual(self.state.live.row(doc['id'])[1],'text_review')

    def test_save_question_is_answered_while_claude_works(self):
        review=self.native.prepare(900,'1');cloud=self.client.cloud
        body={'document_id':900,'actor':'1','review_token':review['review_token'],'text':review['text'],'snapshot':self.snapshot()}
        policy,during,outcome=self.policy_while(self.client,'cloud',lambda:self.native.dispatch('/native/approve',body),cloud)
        self.assertEqual(during,'cloud_in_flight');self.assertTrue(policy['requires_receipt'])
        self.assertTrue(self.native.result(900,'1',outcome['receipt'])['proposal'])
        self.assertEqual(len(self.client.calls),1)

    def test_running_request_cannot_be_sent_restarted_or_reviewed_again(self):
        review=self.native.prepare(900,'1');refused=[]
        def cloud(text,*request):
            for call in (lambda:self.native.prepare(900,'1'),lambda:self.native.restart(900,'1','cloud_uncertain'),
                         lambda:self.native.approve(900,'1',review['review_token'],review['text'])):
                try:call()
                except PipelineError as error:refused.append(str(error))
            return copy.deepcopy(fixture.VALUE)
        with patch.object(self.client,'cloud',cloud):self.native.approve(900,'1',review['review_token'],review['text'])
        self.assertEqual(refused,['still_running','restart_state_changed','review_expired_or_consumed'])
        self.assertEqual(self.state.live.row(900)[1],'metadata_review')

    def test_save_question_is_answered_while_page_one_is_read(self):
        policy,_,outcome=self.policy_while(self.api,'first_page_text',lambda:self.native.prepare(660,'1'),lambda i:'Safe synthetic text')
        self.assertFalse(policy['requires_receipt']);self.assertEqual(outcome['text'],'Safe synthetic text')

    def test_document_opened_by_a_user_during_poll_is_not_added_twice(self):
        doc=dict(copy.deepcopy(self.api.doc),id=950);self.api.docs.append(doc)
        self.native.prepare(950,'1');before=self.state.live.row(950)
        self.accept_new_documents()
        with self.state.db:
            self.state.db.execute('DELETE FROM documents WHERE id=950')
        def meanwhile(i):
            with self.state.mutex,self.state.db:self.state.db.execute("INSERT INTO documents(id,status) VALUES (950,'needs_local_review')")
            return 'Safe synthetic text'
        with patch.object(self.api,'first_page_text',meanwhile):self.state.poll(self.api,self.profile)
        self.assertEqual(self.state.live.row(950),before)

    def test_unreadable_document_is_not_downloaded_every_minute(self):
        doc=dict(copy.deepcopy(self.api.doc),id=960);self.api.docs.append(doc)
        self.accept_new_documents()
        reads=[];clock=[1000.0]
        def unreadable(i):
            if i==960:reads.append(clock[0])
            raise b.FirstPageError('first_page_unavailable')
        with patch.object(self.api,'first_page_text',unreadable),patch.object(b.time,'monotonic',lambda:clock[0]):
            for _ in range(180):
                self.api.server_time=b.dt.datetime.now(b.UTC);self.state.poll(self.api,self.profile);clock[0]+=60
        self.assertEqual(reads[1]-reads[0],60);self.assertLess(len(reads),12)
        self.assertLessEqual(max(y-x for x,y in zip(reads,reads[1:])),3660)
        self.state.retries.clear();self.state.poll(self.api,self.profile)
        self.assertEqual(self.state.live.row(960)[1],'text_review')


class InventoryTests(unittest.TestCase):
    def api(self,pages):
        api=b.Paperless.__new__(b.Paperless);self.queries=[]
        def get(path):
            self.queries.append(dict(urllib.parse.parse_qsl(path.partition('?')[2])));return pages.pop(0)
        api.get=get;return api

    def test_only_new_documents_are_listed_and_without_text(self):
        api=self.api([{'count':900,'results':[{'id':720},{'id':715}],'next':'ignored'},{'count':900,'results':[{'id':704},{'id':703},{'id':1}],'next':'ignored'}])
        self.assertEqual([d['id'] for d in api.new_documents(703)],[720,715,704])
        self.assertEqual(len(self.queries),2)
        self.assertEqual({q['fields'] for q in self.queries},{'id,added,tags'});self.assertEqual({q['ordering'] for q in self.queries},{'-id'})

    def test_ignored_order_or_changed_inventory_stops_instead_of_missing_documents(self):
        for pages in ([{'count':2,'results':[{'id':704},{'id':720}],'next':None}],
                      [{'count':2,'results':[{'id':720}],'next':'x'},{'count':3,'results':[{'id':719}],'next':None}]):
            with self.assertRaises(b.SafeError):self.api(pages).new_documents(703)

    def test_single_document_must_be_exactly_the_requested_one(self):
        self.assertEqual(self.api([{'results':[{'id':704}]}]).document(704),{'id':704})
        for results in ([],[{'id':705}],[{'id':704},{'id':705}]):
            with self.assertRaises(b.SafeError):self.api([{'results':results}]).document(704)

    def test_request_passes_the_endpoint_allowlist(self):
        api=b.Paperless.__new__(b.Paperless);api.base='http://PaperlessNGX:8000';api.token='synthetic';paths=[]
        class Opener:
            def open(self,request,timeout):paths.append(request.full_url);raise TimeoutError()
        api.opener=Opener()
        for call in (lambda:api.new_documents(703),lambda:api.document(704)):
            with self.assertRaises(TimeoutError):call()
        self.assertEqual(len(paths),2)


class GatewayWaitingTests(unittest.TestCase):
    def test_saving_one_document_never_waits_for_another(self):
        reached=threading.Event();release=threading.Event();order=[]
        class Transport:
            def request(self,target,method,path,headers,body=None):
                if target=='bridge':
                    if b'"document_id": 700' in body:reached.set();release.wait(10)
                    return Reply.json({'requires_receipt':False,'completed_ai_step':False})
                if path=='/api/ui_settings/':return Reply.json({'user':{'id':1},'permissions':['change_document'],'settings':{'ai_enabled':True}})
                return Reply.json({'id':int(path.split('/')[3]),'user_can_change':True})
        gateway=Gateway(Transport(),public_origins=['http://privacy.test'],technical_key=lambda:'k',bridge_key=lambda:'k')
        headers={'Host':'privacy.test','Authorization':'Token '+'a'*40}
        save=lambda i:order.append((i,gateway.handle('PATCH',f'/api/documents/{i}/',headers,b'{}').status))
        slow=threading.Thread(target=save,args=(700,));slow.start();self.assertTrue(reached.wait(5))
        other=threading.Thread(target=save,args=(701,));same=threading.Thread(target=save,args=(700,))
        other.start();other.join(3);same.start();same.join(.2)
        self.assertEqual(order,[(701,200)]);release.set()
        for thread in (slow,same):thread.join(5)
        self.assertEqual(order,[(701,200),(700,200),(700,200)])


if __name__=='__main__':unittest.main()
