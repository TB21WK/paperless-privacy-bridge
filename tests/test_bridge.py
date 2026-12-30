import sys
import contextlib
import base64
import threading
import socketserver
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer as RealServer
import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))

spec = importlib.util.spec_from_file_location('bridge', Path(__file__).parents[1] / 'bridge.py')
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)

class API:
    base = 'http://PaperlessNGX:8000'
    def __init__(self, docs):
        self.docs = docs
        self.server_time = dt.datetime.now(b.UTC)
    def documents(self):
        return self.docs
    def new_documents(self,after):
        return [d for d in self.docs if d['id']>after]
    def document(self,i):
        return next(d for d in self.docs if d['id']==i)
    def first_page_text(self,i):
        return next(d['content'] for d in self.docs if d['id']==i)

def doc(i, added=None, tags=None, content='Ute hat eine Rechnung 12345678'):
    return {'id':i, 'added':added or dt.datetime.now(b.UTC).isoformat(), 'tags':[64] if tags is None else tags, 'content':content}

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = b.State(self.tmp.name)
        self.api = API([doc(703), doc(10)])
    def tearDown(self):
        self.s.db.close()
        self.s.lock.close()
        self.tmp.cleanup()
    def baseline(self):
        return self.s.baseline(self.api,64)
    def make_new(self, *docs):
        # Advance fake clock beyond cutoff, without real waiting.
        now = dt.datetime.now(b.UTC) + dt.timedelta(minutes=3)
        self.api.server_time = now
        for d in docs:
            d['added'] = (now - dt.timedelta(seconds=1)).isoformat()
        self.api.docs += list(docs)
        class Clock:
            @staticmethod
            def now(tz): return now
            fromisoformat = dt.datetime.fromisoformat
        with patch.object(b.dt, 'datetime', Clock):
            self.s.poll(self.api, {})
    def test_missing_baseline_fails(self):
        with self.assertRaises(b.SafeError): self.s.export_manifest()
    def test_baseline_no_reinit_and_manifest(self):
        count, cutoff, digest = self.baseline()
        self.assertEqual(count, 2)
        self.assertEqual(len(digest), 64)
        self.assertEqual(json.loads((Path(self.tmp.name)/'baseline.json').read_text())['snapshot']['ids'], [10,703])
        with self.assertRaises(b.SafeError): self.baseline()
    def test_baseline_of_an_empty_installation_without_inbox_tag(self):
        self.api.docs=[]
        self.assertEqual(self.s.baseline(self.api)[0],0)
        self.assertIsNone(self.s.settings()['inbox_tag'])
        self.make_new(doc(1,tags=[64]))
        self.assertEqual(self.s.db.execute('SELECT count(*) FROM documents').fetchone()[0],0)
        # Any tag may be chosen later; nothing depends on a fixed ID.
        self.s.save_settings({'daily_limit':50,'confirm_hints':True,'inbox_tag':7})
        self.make_new(doc(2,tags=[7]))
        self.assertEqual([r[0] for r in self.s.db.execute('SELECT id FROM documents')],[2])
    def test_pagination_failure_no_commit(self):
        with patch.object(self.api,'documents',side_effect=[self.api.docs, RuntimeError()]):
            with self.assertRaises(RuntimeError): self.baseline()
        self.assertFalse(self.s.meta())
        self.assertEqual(self.s.db.execute('SELECT count(*) FROM documents').fetchone()[0],0)
    def test_changed_inventory(self):
        with patch.object(self.api,'documents',side_effect=[self.api.docs, [doc(703)]]):
            with self.assertRaises(b.SafeError): self.baseline()
        self.assertFalse(self.s.meta())
    def test_old_hidden_and_missing_timestamp_excluded(self):
        self.baseline()
        self.api.docs += [doc(999,'2020-01-01T00:00:00Z'), {'id':1000,'tags':[64]}]
        self.s.poll(self.api,{})
        rows=dict(self.s.db.execute('SELECT id,status FROM documents'))
        self.assertEqual(rows[999], 'excluded_old_or_uncertain')
        self.assertEqual(rows[1000], 'excluded_old_or_uncertain')
    def test_id_703_never_processed_and_restart_dedup(self):
        self.baseline()
        self.make_new(doc(704))
        before=self.s.db.execute('SELECT * FROM documents WHERE id=704').fetchone()
        self.s.db.close();self.s.lock.close()
        self.s=b.State(self.tmp.name)
        self.make_new(doc(705))
        self.assertEqual(before,self.s.db.execute('SELECT * FROM documents WHERE id=704').fetchone())
        self.assertEqual(self.s.db.execute('SELECT status FROM documents WHERE id=703').fetchone()[0],'excluded_baseline')
    def test_delayed_tag_not_lost(self):
        self.baseline()
        d=doc(704,tags=[])
        self.make_new(d)
        self.assertIsNone(self.s.db.execute('SELECT id FROM documents WHERE id=704').fetchone())
        d['tags']=[64]
        self.make_new()
        self.assertIsNotNone(self.s.db.execute('SELECT id FROM documents WHERE id=704').fetchone())
    def test_future_added_is_deferred(self):
        self.baseline()
        self.api.docs.append(doc(704,(dt.datetime.now(b.UTC)+dt.timedelta(minutes=4)).isoformat()))
        self.s.poll(self.api,{})
        self.assertIsNone(self.s.db.execute('SELECT id FROM documents WHERE id=704').fetchone())
    def test_client_pages_locally_and_does_not_follow_next_origin(self):
        api=b.Paperless.__new__(b.Paperless)
        pages=[{'count':2,'results':[doc(1)],'next':'https://evil.invalid/token'}, {'count':2,'results':[doc(2)],'next':None}]
        with patch.object(api,'get',side_effect=pages) as get:
            self.assertEqual([d['id'] for d in api.documents()],[1,2])
            self.assertTrue(all(call.args[0].startswith('/api/documents/?') for call in get.call_args_list))
    def test_client_rejects_incomplete_inventory(self):
        api=b.Paperless.__new__(b.Paperless)
        with patch.object(api,'get',return_value={'count':2,'results':[doc(1)],'next':None}):
            with self.assertRaises(b.SafeError): api.documents()

    def test_masking_and_fail_closed(self):
        text,status=b.redact('Ute ute@example.org +49 123 456789 Musterstraße 12\nKundennummer: AXYZ123', {'people':[{'values':['Ute']}]})
        self.assertEqual(status,'blocked_profile_incomplete')
        for secret in ['Ute','example.org','456789','Musterstraße','AXYZ123']:
            self.assertNotIn(secret,text)
        self.assertEqual(b.redact('',{})[1],'blocked_empty_or_large')
    def test_hotel_invoice_identifiers_without_private_fixture(self):
        raw=('Guest: Sample Guest\nExampleStr 42\nMembership No. / Sample label : 1234567890123A7Q\n'
             'Card XXXXXXXXXXXX4321\nPhone: (030) 12345678\n')
        masked,status=b.redact(raw,{'people':[{'values':['Sample Guest']}]})
        for value in ('Sample Guest','ExampleStr','42','1234567890123A7Q','4321','12345678'):
            self.assertNotIn(value,masked)
        self.assertEqual(status,'blocked_profile_incomplete')
    def test_amounts_and_invoice_dates_are_not_generic_phone_numbers(self):
        raw='Coffee 250.00\nTreatment 11,000.00\nCredit -2,500.00\nTotal 8,897.80\nDate 07.11.2026\nDate 2026-11-07\nRate 21%'
        masked,_=b.redact(raw,{})
        self.assertEqual(masked,raw)
    def test_suspicious_numbers_do_not_consume_adjacent_lines(self):
        masked,_=b.redact('12345678\n250.00\n2026-11-07',{})
        self.assertEqual(masked,'[PRIVATE]\n250.00\n2026-11-07')

    def test_full_international_phone_before_generic_digits(self):
        masked,_=b.redact('Phone\n+49 0000 12345678\nAmount\n250.00',{})
        self.assertNotIn('+49',masked)
        self.assertNotIn('0000',masked)
        self.assertNotIn('12345678',masked)
        self.assertIn('250.00',masked)

    def test_proposal_allowlist(self):
        with self.assertRaises(b.SafeError): b.validate_proposal({'owner':1})
        value={'title':'Test','tags':[64],'document_type':None,'correspondent':None,'created':'2026-11-06'}
        self.assertEqual(json.loads(b.validate_proposal(value)),value)
        value['tags']=[True]
        with self.assertRaises(b.SafeError): b.validate_proposal(value)
    def test_ui_auth_csrf_escape_and_local_approval(self):
        self.baseline()
        self.make_new(doc(704,content='<script>alert(1)</script>'))
        ready=threading.Event()
        holder={}
        class LocalServer(RealServer):
            def server_bind(self):
                socketserver.TCPServer.server_bind(self)
                self.server_name='localhost'
                self.server_port=self.socket.getsockname()[1]
        def server_factory(address, handler):
            server=LocalServer(('127.0.0.1',0),handler)
            holder['server']=server
            ready.set()
            return server
        real_poll=b.State.poll
        original=Path.read_text
        def read(path, *args, **kwargs):
            if str(path)=='/run/secrets/ui_password': return 'x'*32
            return original(path,*args,**kwargs)
        with patch.object(b.Path,'read_text',read), patch.object(b,'ThreadingHTTPServer',server_factory), patch.object(b.State,'poll',return_value=None):
            thread=threading.Thread(target=b.serve,args=(self.s,self.api,{}),daemon=True)
            thread.start()
            self.assertTrue(ready.wait(20))
            server=holder['server']
            url='http://127.0.0.1:'+str(server.server_port)
            auth='Basic '+base64.b64encode(('review:'+('x'*32)).encode()).decode()
            def request(path='/', data=None):
                return urllib.request.urlopen(urllib.request.Request(url+path,data=data,headers={'Authorization':auth,'Content-Type':'application/x-www-form-urlencoded'}))
            try:
                with self.assertRaises(urllib.error.HTTPError) as error: urllib.request.urlopen(url)
                self.assertEqual(error.exception.code,401)
                with request() as response:
                    body=response.read().decode()
                    self.assertEqual(response.headers['Cache-Control'],'no-store')
                self.assertNotIn('<script>',body)
                self.assertIn('&lt;script&gt;',body)
                with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(url+'/exclusions')
                self.assertEqual(error.exception.code,401)
                with request('/exclusions') as response:exclusions=response.read().decode()
                rule_revision=b.re.search('name="revision" value="([^"]+)"',exclusions).group(1)
                local_csrf=b.re.search('name="csrf" value="([^"]+)"',exclusions).group(1)
                rule_form={'csrf':local_csrf,'revision':rule_revision,'values':'Synthetic </textarea><script> private phrase'}
                with self.assertRaises(urllib.error.HTTPError):request('/exclusions',urllib.parse.urlencode(dict(rule_form,csrf='invalid')).encode())
                with request('/exclusions',urllib.parse.urlencode(rule_form).encode()) as response:self.assertEqual(response.status,200)
                with request('/exclusions') as response:exclusions=response.read().decode()
                self.assertIn('&lt;script&gt;',exclusions);self.assertNotIn('<script>',exclusions)
                with self.assertRaises(urllib.error.HTTPError):request('/exclusions',urllib.parse.urlencode(rule_form).encode())
                rule_form['revision']=b.re.search('name="revision" value="([^"]+)"',exclusions).group(1)
                rule_form['values']=''
                with request('/exclusions',urllib.parse.urlencode(rule_form).encode()) as response:self.assertEqual(response.status,200)
                self.assertEqual(self.s.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0],0)
                with self.assertRaises(urllib.error.HTTPError) as error: request('/approve',b'csrf=bad&id=704&checked=yes&proposal=%7B%7D')
                self.assertEqual(error.exception.code,400)
                csrf=b.re.search('name="csrf" value="([^"]+)"',body).group(1)
                payload=urllib.parse.urlencode({'csrf':csrf,'id':704,'checked':'yes','proposal':json.dumps({'title':'Test','tags':[],'document_type':None,'correspondent':None,'created':None})}).encode()
                with request('/approve',payload) as response: self.assertEqual(response.status,200)
                self.assertEqual(self.s.db.execute('SELECT status FROM documents WHERE id=704').fetchone()[0],'approved_dry_run')
                with self.assertRaises(urllib.error.HTTPError) as error: urllib.request.urlopen(url+'/settings')
                self.assertEqual(error.exception.code,401)
                with request('/settings') as response:
                    settings=response.read().decode()
                    self.assertEqual(response.headers['Cache-Control'],'no-store')
                revision=b.re.search('name="revision" value="([^"]+)"',settings).group(1)
                fields={'csrf':csrf,'revision':revision,'person-1_names':'Synthetic </textarea><script> Person'}
                with self.assertRaises(urllib.error.HTTPError): request('/settings',urllib.parse.urlencode(dict(fields,csrf='wrong')).encode())
                self.assertFalse((Path(self.tmp.name)/'privacy.json').exists())
                with request('/settings',urllib.parse.urlencode(fields).encode()) as response:
                    saved=response.read().decode()
                    self.assertNotIn('Synthetic',saved)
                self.assertTrue((Path(self.tmp.name)/'privacy.json').exists())
                with self.assertRaises(urllib.error.HTTPError): request('/settings',urllib.parse.urlencode(fields).encode())
                with request('/settings') as response:
                    page=response.read().decode()
                    self.assertNotIn('<script>',page)
                    self.assertIn('&lt;script&gt;',page)
                self.assertEqual(self.s.db.execute('SELECT status FROM documents WHERE id=703').fetchone()[0],'excluded_baseline')
                with request('/settings') as response:
                    page=response.read().decode()
                settings_rev=b.re.search('name="revision" value="([^"]+)"',page).group(1)
                complete={'csrf':csrf,'revision':settings_rev}
                for person in b.DEFAULT_PEOPLE:
                    complete[person+'_names']=person
                    for category in b.CATEGORIES:
                        complete[person+'_reviewed_'+category]='yes'
                with request('/settings',urllib.parse.urlencode(complete).encode()) as response:
                    self.assertEqual(response.status,200)
                profile=b.settings_profile({key:[value] for key,value in complete.items()})
                current=next(d for d in self.api.docs if d['id']==704)
                with self.s.mutex,self.s.db:
                    self.s.record_page_scope(current,'Sanitized test')
                    self.s.preview.enroll(current,'Sanitized test',b.profile_revision(profile))
                with self.assertRaises(urllib.error.HTTPError) as error: urllib.request.urlopen(url+'/pipeline')
                self.assertEqual(error.exception.code,401)
                with request('/pipeline') as response:
                    page=response.read().decode()
                    self.assertIn('Lokale Simulation',page)
                revision=b.re.search('name="revision" value="([^"]+)"',page).group(1)
                step={'csrf':csrf,'id':'704','revision':revision,'checked':'yes','text':'Approved sanitized text'}
                with request('/simulate-text',urllib.parse.urlencode(step).encode()) as response:
                    self.assertEqual(response.status,200)
                with self.assertRaises(urllib.error.HTTPError): request('/simulate-text',urllib.parse.urlencode(step).encode())
                with request('/pipeline') as response: page=response.read().decode()
                revision=b.re.search('name="revision" value="([^"]+)"',page).group(1)
                step={'csrf':csrf,'id':'704','revision':revision,'checked':'yes','title':'Checked test','tags':'','document_type':'','correspondent':'','created':''}
                with patch.object(self.api,'catalogs',return_value={'tags':[],'document_types':[],'correspondents':[]},create=True):
                    with request('/simulate-metadata',urllib.parse.urlencode(step).encode()) as response:
                        self.assertEqual(response.status,200)
                self.assertEqual(self.s.preview.row(704)[1],'simulated_done')
                with request('/live') as response:
                    live_page=response.read().decode()
                    self.assertIn('Textübertragung: gesperrt',live_page)
                self.api.server_time=dt.datetime.now(b.UTC)
                with self.s.mutex:
                    self.s.live=b.LiveWorkflow(self.s,self.api,b.LivePolicy(True,True,'1c065c94-7c63-412f-bcea-10f4537e8166'))
                counts={'send':0,'patch':0}
                class FakeLiveClient:
                    def cloud(inner,text):
                        counts['send']+=1
                        return {'title':'<script>synthetic</script>','tags':[],'document_type':None,'correspondent':None,'created':None}
                    def patch(inner,i,plan):
                        counts['patch']+=1
                        item=next(d for d in self.api.docs if d['id']==i)
                        item.update(plan)
                        return item
                self.s.live.client=FakeLiveClient()
                with patch.object(b.State,'poll',lambda st,api,_:real_poll(st,api,profile)):
                    self.make_new(doc(905,content='Safe test text'))
                with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(url+'/live')
                self.assertEqual(error.exception.code,401)
                with request('/live') as response:page=response.read().decode()
                revision=b.re.search('name="revision" value="([^"]+)"',page).group(1)
                step={'csrf':csrf,'id':'905','revision':revision,'text':'Safe test text','checked':'yes'}
                with self.assertRaises(urllib.error.HTTPError):request('/live-send',urllib.parse.urlencode(dict(step,csrf='invalid')).encode())
                self.assertEqual(counts['send'],0)
                with request('/live-send',urllib.parse.urlencode(step).encode()) as response:self.assertEqual(response.status,200)
                self.assertEqual(counts,{'send':1,'patch':0})
                with request('/live') as response:
                    page=response.read().decode()
                    self.assertIn('&lt;script&gt;',page)
                    self.assertNotIn('<script>',page)
                revision=b.re.search('name="revision" value="([^"]+)"',page).group(1)
                step={'csrf':csrf,'id':'905','revision':revision,'title':'Checked HTTP invoice','tags':'','document_type':'','correspondent':'','created':''}
                with patch.object(self.api,'catalogs',return_value={'tags':[],'document_types':[],'correspondents':[]},create=True):
                    with request('/live-plan',urllib.parse.urlencode(step).encode()) as response:self.assertEqual(response.status,200)
                    self.assertEqual(counts['patch'],0)
                    with request('/live') as response:page=response.read().decode()
                    revision=b.re.search('name="revision" value="([^"]+)"',page).group(1)
                    final={'csrf':csrf,'id':'905','revision':revision}
                    with self.assertRaises(urllib.error.HTTPError):request('/live-apply',urllib.parse.urlencode(final).encode())
                    self.assertEqual(counts['patch'],0)
                    final['checked']='yes'
                    with request('/live-apply',urllib.parse.urlencode(final).encode()) as response:self.assertEqual(response.status,200)
                    with self.assertRaises(urllib.error.HTTPError):request('/live-apply',urllib.parse.urlencode(final).encode())
                self.assertEqual(counts,{'send':1,'patch':1})
                self.assertEqual(self.s.live.row(905)[1],'completed')

                self.assertEqual(self.s.db.execute('SELECT status FROM documents WHERE id=703').fetchone()[0],'excluded_baseline')


            finally:
                server.shutdown();server.server_close();thread.join(3)

    def test_profile_storage_permissions_and_reload(self):
        fields={'person-1_names':['Synthetic Person\nSynthetic Person'], 'person-1_reviewed_names':['yes']}
        profile=b.settings_profile(fields)
        self.assertEqual(profile['people'][0]['values'],['Synthetic Person'])
        self.assertFalse(b.profile_complete(profile))
        b.save_profile(self.tmp.name,profile)
        file=Path(self.tmp.name)/'privacy.json'
        self.assertEqual(file.stat().st_mode & 0o777,0o600)
        with patch.dict(b.os.environ,{'STATE_DIR':self.tmp.name}):
            self.assertEqual(b.load_profile(),profile)
        with patch.object(b.os,'replace',side_effect=OSError()):
            with self.assertRaises(OSError): b.save_profile(self.tmp.name,{'people':[]})
        self.assertEqual(json.loads(file.read_text()),profile)
        self.assertFalse(list(Path(self.tmp.name).glob('.privacy-*')))
    def test_profile_validation(self):
        for fields in ({'person-1_names':['x']},{'person-1_names':['aa','bb']},{'person-1_names':['x'*501]}):
            with self.assertRaises(b.SafeError): b.settings_profile(fields)
        fields={}
        for person in b.DEFAULT_PEOPLE:
            fields[person+'_names']=[person]
            for category in b.CATEGORIES:
                fields[person+'_reviewed_'+category]=['yes']
        profile=b.settings_profile(fields)
        self.assertTrue(b.profile_complete(profile))
        masked,status=b.redact('person-1 person-2 person-3',profile)
        self.assertNotIn('person-1',masked)
        self.assertEqual(status,'needs_local_review')

    def test_people_come_from_the_profile(self):
        complete=lambda *ids:{'people':[{'id':i,'values':['Synthetic '+str(i)],'reviewed_categories':sorted(b.CATEGORIES)} for i in ids]}
        self.assertEqual(b.profile_people(complete('beta','alpha')),('beta','alpha'))
        self.assertEqual(b.profile_people({}),b.DEFAULT_PEOPLE)
        self.assertEqual([p['id'] for p in b.settings_profile({},('beta','alpha'))['people']],['beta','alpha'])
        for ids in (('alpha',),('alpha','beta','gamma','delta')):self.assertTrue(b.profile_complete(complete(*ids)))
        unfinished=complete('alpha','beta');unfinished['people'][1]['reviewed_categories'].pop()
        for value in ({},{'people':[]},unfinished,complete('alpha','alpha'),complete('A B'),complete(None),complete(*'abcdefg')):self.assertFalse(b.profile_complete(value))
        for value in (complete('alpha','alpha'),complete('"><script>'),complete(*'abcdefg'),{'people':['alpha']}):
            with self.assertRaises(b.SafeError):b.profile_people(value)

    def test_single_process_lock(self):
        with self.assertRaises(BlockingIOError): b.State(self.tmp.name)
    def test_no_redirect(self):
        with self.assertRaises(b.SafeError): b.NoRedirect().redirect_request(None,None,None,None,None,None)

if __name__ == '__main__': unittest.main()
