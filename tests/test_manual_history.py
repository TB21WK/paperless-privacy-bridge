import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import bridge as b
import live
from pipeline import PipelineError,digest
import test_native as fixture


class ManualHistoryTests(unittest.TestCase):
    setUp=fixture.NativeTests.setUp
    tearDown=fixture.NativeTests.tearDown

    def test_660_opens_locally_without_rewriting_baseline_or_old_row(self):
        before=self.state.meta();manifest=(self.state.directory/'baseline.json').read_bytes()
        old=self.state.db.execute('SELECT * FROM documents WHERE id=660').fetchone()
        meta=list(self.state.db.execute('SELECT * FROM live_meta ORDER BY key'))
        review=self.native.prepare(660,'1')
        self.assertEqual(review['text'],'Safe synthetic text')
        self.assertEqual(self.client.calls,[])
        self.assertEqual(self.state.meta(),before)
        self.assertEqual((self.state.directory/'baseline.json').read_bytes(),manifest)
        self.assertEqual(self.state.db.execute('SELECT * FROM documents WHERE id=660').fetchone(),old)
        self.assertEqual(list(self.state.db.execute('SELECT * FROM live_meta ORDER BY key')),meta)
        self.assertEqual(self.state.live.native_owner(660),'1')
        self.assertTrue(self.state.has_page_scope(660,self.state.live.row(660)[2]))

    def test_every_document_id_can_be_reviewed_sent_and_restarted(self):
        for count,i in enumerate((1,659,703),1):
            with self.subTest(i=i):
                doc=next(d for d in self.api.docs if d['id']==i);doc.update(dict(self.api.doc,id=i,added='2020-01-01T00:00:00Z',tags=[]))
                review=self.native.prepare(i,'1')
                self.assertEqual(review['text'],'Safe synthetic text');self.assertEqual(len(self.client.calls),count-1)
                self.native.approve(i,'1',review['review_token'],review['text'])
                self.assertEqual(len(self.client.calls),count)
                doc['title']='Changed afterwards'
                self.assertEqual(self.native.restart(i,'1','review_outdated'),{'restarted':True})
                self.assertEqual(self.state.db.execute('SELECT status FROM documents WHERE id=?',(i,)).fetchone()[0],'excluded_baseline')

    def test_background_poll_keeps_old_documents_excluded(self):
        self.state.poll(self.api,self.profile)
        self.assertEqual(self.state.db.execute('SELECT id FROM live_jobs WHERE id<=703').fetchall(),[])
        self.assertEqual(self.client.calls,[])
        with self.state.db:self.state.live.enroll(next(d for d in self.api.docs if d['id']==660),'Synthetic page one','profile')
        self.assertIsNone(self.state.db.execute('SELECT id FROM live_jobs WHERE id=660').fetchone())

    def test_explicit_send_of_660_runs_only_once_and_caches_result(self):
        review=self.native.prepare(660,'1')
        receipt=self.native.approve(660,'1',review['review_token'],review['text'])['receipt']
        self.assertEqual(len(self.client.calls),1)
        self.assertTrue(self.native.result(660,'1',receipt)['proposal'])
        cached=self.native.prepare(660,'1')
        self.assertTrue(cached['cached']);self.assertEqual(cached['text'],'')
        self.assertEqual(len(self.client.calls),1)

    def test_completed_and_uncertain_jobs_never_get_reenrolled(self):
        self.native.prepare(660,'1')
        for phase in ('cloud_uncertain','completed','completed_verified','native_save_uncertain'):
            with self.state.db:self.state.db.execute('UPDATE live_jobs SET phase=? WHERE id=660',(phase,))
            before=self.state.live.row(660)
            with self.assertRaises(PipelineError):self.native.prepare(660,'1')
            self.assertEqual(self.state.live.row(660),before)
        self.assertEqual(self.client.calls,[])

    def test_other_actor_cannot_claim_historical_review(self):
        self.native.prepare(660,'1')
        with self.assertRaises(PipelineError):self.native.prepare(660,'2')
        self.assertEqual(self.state.live.native_owner(660),'1')
        self.assertEqual(self.client.calls,[])

    def test_prior_external_history_without_job_does_not_allow_retry(self):
        with self.state.db:self.state.live.event(660,'text_approved_and_send_started')
        with self.assertRaises(PipelineError):self.native.prepare(660,'1')
        self.assertIsNone(self.state.db.execute('SELECT id FROM live_jobs WHERE id=660').fetchone())
        self.assertEqual(self.client.calls,[])

    def test_manual_save_preserves_absent_input_tag_and_other_permissions(self):
        review=self.native.prepare(660,'1')
        receipt=self.native.approve(660,'1',review['review_token'],review['text'])['receipt']
        original=copy.deepcopy(next(d for d in self.api.docs if d['id']==660))
        changes={'id':660,'title':'Historical synthetic reviewed title'}
        ready=self.native.prepare_save(660,'1',receipt,changes)
        self.native.claim_save(660,'1',receipt,ready['save_token'],ready['changes'])
        doc=next(d for d in self.api.docs if d['id']==660);doc['title']=changes['title']
        self.assertTrue(self.native.saved(660,'1',ready['save_token'],True)['verified'])
        for key in ('tags','owner','permissions','content'):self.assertEqual(doc[key],original[key])


if __name__=='__main__':unittest.main()
