"""Finished steps keep the journal but no document text; synthetic only."""
import json
import os
import subprocess
import sys
import time
import unittest

import bridge as b
from gateway.migrate_nas import STATE_SCRIPT,compare_state
from pipeline import PipelineError,PreviewPipeline,digest
import test_native as fixture

SECRET='Safe synthetic text'


class RetentionTests(unittest.TestCase):
    setUp=fixture.NativeTests.setUp
    tearDown=fixture.NativeTests.tearDown
    approved=fixture.NativeTests.approved

    def fill(self,i=900):
        """The other two tables which hold the same text in production."""
        PreviewPipeline(self.state)
        with self.state.db:
            self.state.db.execute("INSERT OR REPLACE INTO documents(id,status,masked,digest) VALUES (?,'needs_local_review',?,'d')",(i,SECRET))
            self.state.db.execute("INSERT INTO pipeline_jobs(id,phase,source,profile,text) VALUES (?,'await_text_review','s','p',?)",(i,SECRET))

    def texts(self,i=900):
        return [self.state.db.execute(f'SELECT {column} FROM {table} WHERE id=?',(i,)).fetchone()[0] for table,column in self.state.TEXTS]

    def save(self,success=True):
        receipt=self.approved();changes={'id':900,'title':'Checked'}
        token=self.native.prepare_save(900,'1',receipt,changes)['save_token']
        self.native.claim_save(900,'1',receipt,token,changes)
        if success:self.api.doc['title']='Checked'
        return self.native.saved(900,'1',token,success)

    def snapshot_state(self):
        script=STATE_SCRIPT.replace('file:/state/','file:'+self.tmp.name+'/').replace("Path('/state')",'Path('+repr(self.tmp.name)+')')
        return json.loads(subprocess.run([sys.executable,'-c',script],capture_output=True,check=True).stdout)

    def test_verified_save_removes_every_copy_but_keeps_the_journal(self):
        self.fill();events=self.state.db.execute('SELECT count(*) FROM live_events').fetchone()[0]
        self.assertTrue(self.save()['verified'])
        self.assertEqual(self.texts(),['','',''])
        self.assertGreater(self.state.db.execute('SELECT count(*) FROM live_events').fetchone()[0],events)
        self.assertEqual(self.state.live.row(900)[1],'completed')
        self.assertTrue(json.loads(self.state.live.row(900)[5])['title'])
        with self.assertRaises(PipelineError) as error:self.native.prepare(900,'1')
        self.assertEqual(str(error.exception),'already_completed')

    def test_unconfirmed_save_keeps_the_text_until_it_is_reconciled(self):
        self.fill();self.save(False)
        self.assertEqual(self.texts(),[SECRET]*3);self.state.purge();self.assertEqual(self.texts(),[SECRET]*3)
        self.api.doc['title']='Checked'
        self.assertTrue(self.state.live.reconcile(900,digest(self.state.live.row(900))))
        self.assertEqual(self.texts(),['','',''])

    def test_purge_cleans_older_finished_steps_only_and_leaves_no_bytes_in_the_file(self):
        marker='UNIQUE-OLD-REMNANT-MARKER'
        self.fill()
        with self.state.db:
            for table,column in self.state.TEXTS:self.state.db.execute(f'UPDATE {table} SET {column}=? WHERE id=900',(marker,))
            self.state.db.execute("UPDATE live_jobs SET phase='completed' WHERE id=900")
        self.native.prepare(660,'1');file=self.state.directory/'state.sqlite3'
        self.assertIn(marker.encode(),file.read_bytes())
        self.assertEqual(self.state.purge(),3);self.assertEqual(self.texts(),['','',''])
        self.assertNotIn(marker.encode(),file.read_bytes())
        self.assertEqual(self.state.live.row(660)[4],SECRET)
        self.assertEqual(self.state.purge(),0)

    def test_only_long_expired_tokens_are_removed(self):
        self.save();now=time.time()
        with self.state.db:
            self.state.db.execute('UPDATE native_reviews SET expires=?',(now-90000,))
            self.state.db.execute('UPDATE native_saves SET expires=?',(now-3600,))
        self.state.purge();count=lambda name:self.state.db.execute('SELECT count(*) FROM '+name).fetchone()[0]
        self.assertEqual([count(n) for n in ('native_reviews','native_saves','native_save_policies')],[0,1,1])
        with self.state.db:self.state.db.execute('UPDATE native_saves SET expires=?',(now-90000,))
        self.state.purge();self.assertEqual([count(n) for n in ('native_saves','native_save_policies')],[0,0])

    def test_upgrade_check_accepts_removed_texts_but_no_other_change(self):
        self.fill();self.native.prepare(660,'1')
        with self.state.db:self.state.db.execute("UPDATE live_jobs SET phase='completed' WHERE id=900")
        before=self.snapshot_state();self.assertEqual(self.state.purge(),3)
        compare_state(before,self.snapshot_state())
        for change in ("UPDATE live_jobs SET proposal='x' WHERE id=900","UPDATE live_jobs SET text='x' WHERE id=660","UPDATE live_events SET action='x'"):
            with self.subTest(change=change):
                before=self.snapshot_state()
                with self.state.db:self.state.db.execute(change)
                with self.assertRaises(RuntimeError):compare_state(before,self.snapshot_state())


if __name__=='__main__':unittest.main()
