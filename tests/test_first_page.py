import copy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).parents[1]))
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
import bridge as b
from first_page import FirstPageError, extract_first_page, MAX_PDF, redaction_only
from pipeline import PipelineError, digest, source_digest, structured_message_request, proposal
import test_native as fixture


def synthetic_pdf(first='FIRST PAGE subject only', second='SECOND PAGE MUST NEVER LEAVE LOCAL PDF'):
    writer=PdfWriter()
    for text in (first,second):
        page=writer.add_blank_page(width=595,height=842)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        stream=DecodedStreamObject()
        # Deliberate ASCII-only synthetic fixture, no private information.
        stream.set_data(('BT /F1 14 Tf 50 750 Td ('+text+') Tj ET').encode('ascii'))
        page[NameObject('/Contents')]=writer._add_object(stream)
    output=io.BytesIO();writer.write(output);return output.getvalue()


class PDFTests(unittest.TestCase):
    def test_real_two_page_pdf_extracts_only_first_page(self):
        text=extract_first_page(synthetic_pdf())
        self.assertIn('FIRST PAGE',text)
        self.assertNotIn('SECOND PAGE',text)
        self.assertNotIn('MUST NEVER',json.dumps(structured_message_request(text,'claude-haiku-5-5')))

    def test_blank_first_page_never_uses_later_page(self):
        with self.assertRaises(FirstPageError):extract_first_page(synthetic_pdf('','Readable second page'))

    def test_invalid_and_oversized_pdf_fail_closed(self):
        for value in (b'not a PDF',b'%PDF-broken',b'%PDF-'+b' '*MAX_PDF):
            with self.assertRaises(FirstPageError):extract_first_page(value)

    def test_editing_allows_redaction_but_never_new_page_words(self):
        self.assertTrue(redaction_only('FIRST PAGE [PRIVATE]', 'FIRST PAGE private sample'))
        self.assertFalse(redaction_only('FIRST PAGE SECOND PAGE SECRET', 'FIRST PAGE private sample'))
        self.assertFalse(redaction_only('SECRET FIRST PAGE', 'FIRST PAGE private sample'))

    def test_parser_timeout_is_silent_and_fail_closed(self):
        import subprocess
        with patch('first_page.subprocess.run',side_effect=subprocess.TimeoutExpired('synthetic',15)):
            with self.assertRaises(FirstPageError):extract_first_page(b'%PDF-synthetic')

    def test_download_is_local_pdf_and_never_uses_inventory_ocr(self):
        opener=MagicMock();response=opener.open.return_value.__enter__.return_value
        response.headers.get_content_type.return_value='application/pdf'
        response.read.return_value=synthetic_pdf()
        with patch.object(b.Path,'read_text',return_value='synthetic-only'),patch.object(b.urllib.request,'build_opener',return_value=opener):
            api=b.Paperless();text=api.first_page_text(900)
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'http://PaperlessNGX:8000/api/documents/900/download/')
        self.assertIn('FIRST PAGE',text);self.assertNotIn('SECOND PAGE',text)
        self.assertEqual(response.read.call_args.args[0],MAX_PDF+1)
        response.headers.get_content_type.return_value='text/plain'
        with self.assertRaises(FirstPageError):api.first_page_text(900)

    def test_sender_is_removed_from_title_even_if_model_repeats_it(self):
        value={'title':'Example & Sons - Rechnung Juli','tags':[], 'correspondent':'Example and Sons','document_type':None,'created':None}
        value['correspondent']='Example & Sons'
        self.assertEqual(proposal(value)['title'],'Rechnung Juli')
        value['title']='Example & Sons'
        self.assertEqual(proposal(value)['title'],'Dokument')

    def test_prompt_separates_subject_and_correspondent(self):
        request=structured_message_request('Fictional first page','claude-haiku-5-5')
        self.assertIn('Nenne darin weder Absender noch Korrespondent',request['system'])
        # The schema stays neutral, so that it never contradicts an own prompt.
        self.assertEqual(request['output_config']['format']['schema']['properties']['title']['description'],'Document title, at most 128 characters.')


class FirstPageReviewTests(unittest.TestCase):
    setUp=fixture.NativeTests.setUp
    tearDown=fixture.NativeTests.tearDown

    def test_legacy_open_review_is_replaced_locally_without_new_model_call(self):
        self.api.doc['content']='FIRST PAGE plus SECOND PAGE FROM OLD OCR'
        with self.state.db:
            self.state.db.execute('DELETE FROM page_scopes')
            self.state.db.execute('UPDATE live_jobs SET text=?,source=? WHERE id=900',('OLD ALL PAGES REVIEW',source_digest(self.api.doc)))
        with patch.object(self.api,'first_page_text',side_effect=lambda i:extract_first_page(synthetic_pdf())):
            review=self.native.prepare(900,'1')
        self.assertIn('FIRST PAGE',review['text']);self.assertNotIn('SECOND PAGE',review['text'])
        self.assertNotIn('OLD ALL PAGES',review['text']);self.assertEqual(self.client.calls,[])
        self.assertTrue(self.state.visible_page_text(900,review['text']))

    def test_long_legacy_all_page_draft_is_replaced_before_text_limit_check(self):
        self.api.doc['content']='FIRST PAGE original. '+('SYNTHETIC SECOND PAGE ONLY. '*2600)
        legacy='OLD ALL PAGE REVIEW '*3400
        self.assertGreater(len(legacy),50000)
        with self.state.db:
            self.state.db.execute('DELETE FROM page_scopes')
            self.state.db.execute('UPDATE live_jobs SET text=?,source=? WHERE id=900',(legacy,source_digest(self.api.doc)))
        with patch.object(self.api,'first_page_text',return_value='FIRST PAGE only local preview'):
            review=self.native.prepare(900,'1')
        self.assertEqual(review['text'],'FIRST PAGE only local preview')
        self.assertEqual(self.state.live.row(900)[4],review['text'])
        self.assertTrue(self.state.visible_page_text(900,review['text']))
        self.assertEqual(self.client.calls,[])

    def test_long_legacy_draft_with_unreadable_first_page_stays_closed(self):
        legacy='SYNTHETIC OLD ALL PAGES '*3000
        with self.state.db:
            self.state.db.execute('DELETE FROM page_scopes')
            self.state.db.execute('UPDATE live_jobs SET text=? WHERE id=900',(legacy,))
        with patch.object(self.api,'first_page_text',side_effect=FirstPageError('first_page_unavailable')):
            with self.assertRaises(FirstPageError):self.native.prepare(900,'1')
        self.assertEqual(self.state.live.row(900)[4],legacy)
        self.assertFalse(self.state.visible_page_text(900,legacy))
        self.assertEqual(self.client.calls,[])

    def test_unscoped_old_token_cannot_send_or_show_stored_all_page_text(self):
        review=self.native.prepare(900,'1')
        with self.state.db:self.state.db.execute('DELETE FROM page_scopes')
        self.assertFalse(self.state.visible_page_text(900,'Safe synthetic text'))
        with self.assertRaises(PipelineError):self.native.approve(900,'1',review['review_token'],'Safe synthetic text')
        self.assertEqual(self.client.calls,[])

    def test_remember_cannot_turn_an_old_all_page_token_into_page_one_proof(self):
        old=self.native.prepare(900,'1')
        with self.state.db:self.state.db.execute('DELETE FROM page_scopes')
        with self.assertRaises(PipelineError):self.native.remember(900,'1',old['review_token'],old['text'],'synthetic text')
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM page_scopes').fetchone()[0],0)
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],0)

    def test_pasting_later_page_into_fresh_review_cannot_send_or_add_rule(self):
        review=self.native.prepare(900,'1')
        text=review['text']+' EXCLUDED SECOND PAGE SECRET'
        with self.assertRaises(PipelineError):self.native.remember(900,'1',review['review_token'],text,'PAGE SECRET')
        with self.assertRaises(PipelineError):self.native.approve(900,'1',review['review_token'],text)
        self.assertEqual(self.client.calls,[])

    def test_first_page_failure_does_not_fall_back_to_full_ocr(self):
        with self.state.db:self.state.db.execute('DELETE FROM page_scopes')
        with patch.object(self.api,'first_page_text',side_effect=FirstPageError('first_page_unavailable')):
            with self.assertRaises(FirstPageError):self.native.prepare(900,'1')
        self.assertEqual(self.client.calls,[])

    def test_old_token_is_invalidated_when_reopening_first_page(self):
        old=self.native.prepare(900,'1')
        with self.state.db:self.state.db.execute('DELETE FROM page_scopes')
        new=self.native.prepare(900,'1')
        self.assertNotEqual(old['review_token'],new['review_token'])
        with self.assertRaises(PipelineError):self.native.approve(900,'1',old['review_token'],old['text'])
        self.assertEqual(self.client.calls,[])

    def test_model_receives_only_the_reviewed_first_page(self):
        with self.state.db:self.state.db.execute('DELETE FROM page_scopes')
        with patch.object(self.api,'first_page_text',side_effect=lambda i:extract_first_page(synthetic_pdf())):
            review=self.native.prepare(900,'1')
            self.native.approve(900,'1',review['review_token'],review['text'])
        self.assertEqual(len(self.client.calls),1)
        self.assertIn('FIRST PAGE',self.client.calls[0]);self.assertNotIn('SECOND PAGE',self.client.calls[0])


if __name__=='__main__':unittest.main()
