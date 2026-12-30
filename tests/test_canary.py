import json
import sqlite3
import urllib.error
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).parents[1]))
import canary as c

class CanaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.job=c.Canary(self.tmp.name);self.job.prepare()
    def tearDown(self):
        self.job.close();self.tmp.cleanup()
    def response(self):
        value={'title':'Synthetic invoice','tags':['Test'],'document_type':'Invoice','correspondent':None,'created':'2026-11-07'}
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps({'stop_reason':'end_turn','content':[{'type':'text','text':json.dumps(value)}]}).encode()
        return opener
    def test_without_exact_approval_no_key_or_network(self):
        with patch.object(c.Path,'read_text',side_effect=AssertionError()):
            with self.assertRaises(c.CanaryError): self.job.send('yes',self.response())
        self.assertEqual(self.job.check()[1],'prepared')
    def test_one_attempt_and_exact_fixed_payload(self):
        opener=self.response()
        with patch.object(c.Path,'read_text',return_value='sk-ant-synthetic-'+('x'*30)):
            self.job.send(c.SHA,opener)
            with self.assertRaises(c.CanaryError): self.job.send(c.SHA,opener)
        request=opener.open.call_args.args[0]
        self.assertEqual(request.data,c.BODY)
        self.assertEqual(request.full_url,c.ENDPOINT)
        self.assertEqual(opener.open.call_count,1)
        self.assertEqual(self.job.check()[1],'completed')
    def test_timeout_survives_restart_and_prepare_cannot_reset(self):
        opener=self.response();opener.open.side_effect=TimeoutError()
        with patch.object(c.Path,'read_text',return_value='sk-ant-synthetic-'+('x'*30)):
            with self.assertRaises(c.CanaryError): self.job.send(c.SHA,opener)
        self.job.close();self.job=c.Canary(self.tmp.name);self.job.prepare()
        self.assertEqual(self.job.check()[1],'uncertain')
        with self.assertRaises(c.CanaryError): self.job.send(c.SHA,self.response())
    def test_crash_in_flight_blocks_and_does_not_read_key(self):
        with self.job.db: self.job.db.execute("UPDATE once_only SET phase='in_flight'")
        with patch.object(c.Path,'read_text',side_effect=AssertionError()):
            with self.assertRaises(c.CanaryError): self.job.send(c.SHA,self.response())
    def test_http_status_without_error_text_headers_or_response(self):
        opener=self.response()
        opener.open.side_effect=urllib.error.HTTPError('https://sensitive.invalid/key',401,'secret error text',{'secret':'header'},io.BytesIO(b'secret response'))
        with patch.object(c.Path,'read_text',return_value='sk-ant-synthetic-'+('x'*30)):
            with self.assertRaises(c.CanaryError): self.job.send(c.SHA,opener)
        self.assertEqual(self.job.diagnostics(),{'error_kind':'http_error','http_status':401})
        stored=repr(self.job.db.execute('SELECT * FROM once_only').fetchall())
        for forbidden in ('secret','sensitive.invalid','sk-ant-'):
            self.assertNotIn(forbidden,stored)
    def test_diagnostic_categories_no_raw_error_messages(self):
        failures=[(TimeoutError('secret-timeout'),'timeout'),(urllib.error.URLError(TimeoutError('secret')),'timeout'),(urllib.error.URLError('secret-host'),'connection_error')]
        for index,(error,kind) in enumerate(failures):
            with self.subTest(kind=kind):
                with tempfile.TemporaryDirectory() as directory:
                    job=c.Canary(directory);job.prepare();opener=self.response();opener.open.side_effect=error
                    try:
                        with patch.object(c.Path,'read_text',return_value='sk-ant-synthetic-'+('x'*30)):
                            with self.assertRaises(c.CanaryError): job.send(c.SHA,opener)
                        self.assertEqual(job.diagnostics(),{'error_kind':kind,'http_status':None})
                    finally: job.close()
    def test_invalid_model_response_classified_without_body(self):
        opener=self.response()
        opener.open.return_value.__enter__.return_value.read.return_value=b'secret-invalid-json'
        with patch.object(c.Path,'read_text',return_value='sk-ant-synthetic-'+('x'*30)):
            with self.assertRaises(c.CanaryError): self.job.send(c.SHA,opener)
        self.assertEqual(self.job.diagnostics(),{'error_kind':'invalid_response','http_status':None})
    def test_old_uncertain_journal_migrates_without_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            db=sqlite3.connect(Path(directory)/'canary.sqlite3')
            db.execute("CREATE TABLE once_only(id INTEGER PRIMARY KEY,request_sha TEXT NOT NULL,phase TEXT NOT NULL,proposal TEXT NOT NULL DEFAULT '{}')")
            db.execute('INSERT INTO once_only(id,request_sha,phase) VALUES (1,?,?)',(c.SHA,'uncertain'));db.commit();db.close()
            job=c.Canary(directory)
            try:
                job.prepare()
                self.assertEqual(job.check()[1],'uncertain')
                self.assertEqual(job.diagnostics(),{'error_kind':'unavailable','http_status':None})
                with patch.object(c.Path,'read_text',side_effect=AssertionError()):
                    with self.assertRaises(c.CanaryError): job.send(c.SHA,self.response())
            finally: job.close()

    def test_thinking_explicitly_disabled_and_truncation_shape_safe(self):
        self.assertEqual(c.REQUEST['thinking'],{'type':'disabled'})
        opener=self.response()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps({'stop_reason':'max_tokens','content':[{'type':'thinking','thinking':'SECRET'}]}).encode()
        with patch.object(c.Path,'read_text',return_value='sk-ant-synthetic-'+('x'*30)):
            with self.assertRaises(c.CanaryError): self.job.send(c.SHA,opener)
        shape=json.loads(self.job.db.execute('SELECT response_shape FROM once_only').fetchone()[0])
        self.assertEqual(shape,{'stop_reason':'max_tokens','block_types':['thinking']})
        self.assertNotIn('SECRET',repr(self.job.db.execute('SELECT * FROM once_only').fetchall()))

    def test_no_private_document_input_or_original_pdf_fields(self):
        self.assertEqual(set(c.REQUEST),{'model','max_tokens','system','messages','thinking'})
        self.assertNotIn('Paperless',c.TEXT)
        self.assertNotIn('Ute Beispiel',c.TEXT)
        self.assertEqual(c.REQUEST['messages'][0]['content'][0]['type'],'text')

if __name__=='__main__': unittest.main()
