import copy
import hashlib
import json
import unittest
from unittest.mock import patch
import bridge as b
from native_backend import NativeBackend
from pipeline import PipelineError,digest
import test_native as native_fixtures


class ExclusionTests(unittest.TestCase):
    setUp=native_fixtures.NativeTests.setUp
    tearDown=native_fixtures.NativeTests.tearDown
    approved=native_fixtures.NativeTests.approved

    def draft(self,text):
        with self.state.db:
            self.state.db.execute('UPDATE live_jobs SET text=? WHERE id=900',(text,))
            self.state.record_page_scope(self.api.doc,text)

    def remember(self,text='Customer Secret42 must stay local',value='Customer Secret42'):
        self.draft(text)
        review=self.native.prepare(900,'1')
        return self.native.remember(900,'1',review['review_token'],text,value)

    def test_rule_rotates_token_and_no_external_action_occurs(self):
        self.draft('Synthetic Secret42 for private use')
        before=self.native.prepare(900,'1');old_revision=b.profile_revision(self.profile)
        result=self.native.remember(900,'1',before['review_token'],'Synthetic Secret42 for private use','Synthetic Secret42')
        self.assertEqual(result['text'],'[PRIVATE] for private use')
        self.assertEqual(result['exclusion_count'],1);self.assertTrue(result['added'])
        self.assertEqual(self.state.live.row(900)[1],'text_review')
        self.assertEqual(self.state.live.row(900)[4],result['text'])
        self.assertEqual(b.profile_revision(self.profile),old_revision)
        self.assertEqual(self.client.calls,[])
        with self.assertRaises(PipelineError):self.native.approve(900,'1',before['review_token'],result['text'])
        self.native.approve(900,'1',result['review_token'],result['text'])
        self.assertEqual(self.client.calls,[result['text']])

    def test_literal_selection_normalization_and_word_boundaries(self):
        for value in ('A+B.C','Secret\n Street 12'):
            with self.state.db:self.state.remember_exclusion(value,'1')
        text,_=self.native.redact('A+B.C stays secret; AABBC stays readable; Secret Street 12 is private',self.profile)
        self.assertNotIn('A+B.C',text);self.assertIn('AABBC',text)
        self.assertNotIn('Secret',text);self.assertNotIn('Street',text)
        with self.state.db:self.state.remember_exclusion('ABCD','1')
        text,_=self.native.redact('ABCD XABCD ABCDE',self.profile)
        self.assertEqual(text,'[PRIVATE] XABCD ABCDE')

    def test_rule_survives_restart_without_resetting_baseline(self):
        self.remember();meta=self.state.meta();base=(self.state.directory/'baseline.json').read_bytes()
        self.state.db.close();self.state.lock.close()
        self.state=b.State(self.tmp.name)
        self.assertEqual(self.state.meta(),meta)
        self.assertEqual((self.state.directory/'baseline.json').read_bytes(),base)
        text,_=b.redact('Customer Secret42 next document',self.state.masking_profile(self.profile))
        self.assertNotIn('Secret42',text)

    def test_other_open_draft_must_be_masked_again_before_send(self):
        review=self.native.prepare(900,'1')
        with self.state.db:self.state.remember_exclusion('Private Future42','local-admin')
        with self.assertRaises(PipelineError):self.native.approve(900,'1',review['review_token'],'Private Future42 leaked')
        self.assertEqual(self.client.calls,[])
        with self.state.db:self.state.db.execute('UPDATE live_jobs SET text=? WHERE id=900',('Private Future42 draft',))
        refreshed=self.native.prepare(900,'1')
        self.assertNotIn('Private Future42',refreshed['text'])

    def test_already_received_proposal_is_not_reprocessed_or_invalidated(self):
        receipt=self.approved();before=self.state.live.row(900)
        with self.state.db:self.state.remember_exclusion('Future private value','local-admin')
        self.assertTrue(self.native.result(900,'1',receipt)['proposal'])
        self.assertEqual(self.state.live.row(900),before)
        self.assertEqual(len(self.client.calls),1)

    def test_wrong_actor_source_or_spent_token_cannot_add_rules(self):
        review=self.native.prepare(900,'1')
        with self.assertRaises(PipelineError):self.native.remember(900,'2',review['review_token'],'Secret42 text','Secret42')
        self.api.doc['title']='Changed synthetic source'
        with self.assertRaises(PipelineError):self.native.remember(900,'1',review['review_token'],'Secret42 text','Secret42')
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],0)
        self.assertEqual(self.client.calls,[])

    def test_invalid_selection_and_placeholder_are_rejected(self):
        review=self.native.prepare(900,'1')
        for value in ('not present','x','[PRIVATE]','\x00bad'):
            text='[PRIVATE] x \x00bad present'
            with self.assertRaises((PipelineError,b.SafeError)):
                self.native.remember(900,'1',review['review_token'],text,value)
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],0)

    def test_masking_failure_rolls_back_rule_and_keeps_review_usable(self):
        self.draft('Secret42 text')
        review=self.native.prepare(900,'1');before=self.state.live.row(900)
        with patch.object(self.native,'redact',side_effect=ValueError('synthetic failure')):
            with self.assertRaises(ValueError):self.native.remember(900,'1',review['review_token'],'Secret42 text','Secret42')
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],0)
        self.assertEqual(self.state.live.row(900),before)

    def test_rule_limit_and_case_insensitive_duplicate(self):
        with self.state.db:
            for i in range(200):self.state.remember_exclusion('SyntheticRule'+str(i),'1')
        with self.state.db:self.assertFalse(self.state.remember_exclusion('SYNTHETICRULE0','1'))
        with self.assertRaises(b.SafeError),self.state.db:self.state.remember_exclusion('OneMoreRule','1')
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],200)

    def test_separately_marked_german_casefold_variants_are_both_masked(self):
        with self.state.db:
            self.assertTrue(self.state.remember_exclusion('Fantasie Groß','1'))
            self.assertTrue(self.state.remember_exclusion('Fantasie GROSS','1'))
            self.assertFalse(self.state.remember_exclusion('fantasie gross','1'))
        text,_=self.native.redact('Fantasie Groß und Fantasie GROSS',self.profile)
        self.assertEqual(text,'[PRIVATE] und [PRIVATE]')

    def test_excluded_baseline_and_unknown_document_cannot_add_rule(self):
        for i in (703,999):
            with self.assertRaises(PipelineError):self.native.remember(i,'1','x'*43,'Secret42 text','Secret42')
        self.assertEqual(self.state.db.execute('SELECT status FROM documents WHERE id=703').fetchone()[0],'excluded_baseline')
        self.assertEqual(self.client.calls,[])

    def test_known_workflow_tag_exception_never_accepts_changed_content(self):
        self.api.doc['tags'].append(77)
        # Rebind the synthetic enrollment before the first review, not a real
        # document or prior provider attempt.
        from pipeline import source_digest
        with self.state.db:self.state.db.execute('UPDATE live_jobs SET source=? WHERE id=900',(source_digest(self.api.doc),))
        receipt=self.approved()
        changes={'id':900,'title':'Reviewed synthetic title'}
        ready=self.native.prepare_save(900,'1',receipt,changes,[77])
        self.native.claim_save(900,'1',receipt,ready['save_token'],ready['changes'])
        self.api.doc.update(changes);self.api.doc['tags'].remove(77);self.api.doc['content']='Unexpected changed synthetic content'
        self.assertFalse(self.native.saved(900,'1',ready['save_token'],True)['verified'])
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')


if __name__=='__main__':unittest.main()
