"""Settings menu, daily limit and inbox tag; synthetic values only."""
import json
from pathlib import Path
import stat
import sys
import unittest

sys.path.insert(0,str(Path(__file__).parents[1]))
import bridge as b
import test_gateway as fixture
from gateway.adapter import Denied
from pipeline import PipelineError

SETTINGS,PROFILE,RULES=('/privacy-bridge/'+name for name in ('settings','profile','rules'))
VALUE={'daily_limit':2,'confirm_hints':False,'inbox_tag':91,'model':'claude-haiku-5-5','instructions':None}
REVIEW='/api/documents/900/privacy_review/'


class SettingsTests(unittest.TestCase):
    call=fixture.GatewayTests.call
    prepare=fixture.GatewayTests.prepare
    approve=fixture.GatewayTests.approve
    save_ready=fixture.GatewayTests.save_ready
    def setUp(self):
        fixture.GatewayTests.setUp(self)
        self.native.profiles=b.ProfileStore(self.state,self.profile)
    def tearDown(self):fixture.GatewayTests.tearDown(self)
    def read(self,path):return json.loads(self.call('GET',path).body)
    def denied(self,code,*args):
        with self.assertRaises(Denied) as caught:self.call(*args)
        self.assertEqual(caught.exception.code,code);return caught.exception

    def test_defaults_keep_the_tag_of_the_existing_baseline(self):
        value=self.read(SETTINGS)
        self.assertEqual(value['value'],{'daily_limit':50,'confirm_hints':True,'inbox_tag':64,'model':'claude-haiku-5-5','instructions':None})
        self.assertEqual(value['status'],{'cloud':True,'write':True,'key':True,'profile':True,'calls':0,'people':3,'rules':0})
        self.assertIn({'id':91,'name':'Invoice'},value['tags']);self.assertEqual(value['csrf_token'],'c'*32)

    def test_saved_values_survive_a_restart_and_reach_the_review(self):
        self.assertEqual(json.loads(self.call('POST',SETTINGS,{'value':VALUE}).body)['value'],VALUE)
        self.assertIs(self.prepare()['confirm_hints'],False)
        self.state.db.close();self.state.lock.close();self.state=b.State(self.tmp.name)
        self.assertEqual(self.state.settings(),VALUE)

    def test_invalid_settings_change_nothing(self):
        for change in ({'daily_limit':0},{'daily_limit':1001},{'daily_limit':True},{'daily_limit':'5'},{'confirm_hints':1},{'inbox_tag':4711},{'inbox_tag':[91]},{'model':'claude-other'},{'model':['x']},{'model':None},{'instructions':''},{'instructions':' x'},{'instructions':'x'*4001},{'instructions':'a\x07b'},{'instructions':5},{'extra':1}):
            self.denied('settings_invalid','POST',SETTINGS,{'value':{**VALUE,**change}})
        self.denied('settings_invalid','POST',SETTINGS,{'value':[]});self.denied('settings_invalid','POST',SETTINGS,{})
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM settings').fetchone()[0],0)

    def choose(self,**change):return self.call('POST',SETTINGS,{'value':{**self.state.settings(),**change}})
    def sent(self):
        calls=[];original=self.state.live.client.cloud
        self.state.live.client.cloud=lambda text,*request:(calls.append(request),original(text))[1]
        return calls

    def test_chosen_model_and_prompt_are_shown_and_used(self):
        value=self.read(SETTINGS)
        self.assertEqual([m['name'] for m in value['models']],['Claude Haiku 5.5','Claude Sonnet 5.6','Claude Opus 5.6'])
        self.assertEqual(b.redact(value['prompt']['default'],self.profile)[0],value['prompt']['default'])
        calls=self.sent();self.assertEqual(self.prepare()['model'],'Claude Haiku 5.5')
        self.choose(model='claude-sonnet-5-6',instructions='Titel auf Englisch.\nHöchstens drei Tags.')
        prepared=self.prepare();self.assertEqual(prepared['model'],'Claude Sonnet 5.6')
        self.call('POST',REVIEW,{'review_token':prepared['review_token'],'text':prepared['text']})
        self.assertEqual(calls,[('claude-sonnet-5-6','Titel auf Englisch.\nHöchstens drei Tags.')])

    def test_approval_is_only_valid_for_the_model_and_prompt_shown(self):
        for change in ({'model':'claude-opus-5-6'},{'instructions':'Anders.'}):
            prepared=self.prepare();self.choose(**change)
            self.denied('request_changed','POST',REVIEW,{'review_token':prepared['review_token'],'text':prepared['text']})
        # Unrelated values leave an open approval valid.
        prepared=self.prepare();self.choose(daily_limit=9)
        self.call('POST',REVIEW,{'review_token':prepared['review_token'],'text':prepared['text']});self.assertEqual(self.model_calls,1)

    def test_other_prompt_offers_a_new_proposal_for_the_same_document(self):
        prepared=self.prepare();self.call('POST',REVIEW,{'review_token':prepared['review_token'],'text':prepared['text']})
        self.assertTrue(self.prepare()['cached']);self.choose(instructions='Anders.')
        self.denied('review_outdated','GET',REVIEW);self.call('POST',REVIEW,{'restart':'review_outdated'})
        self.assertFalse(self.prepare()['cached']);self.assertEqual(self.model_calls,1)

    def test_prompt_with_private_values_is_refused_and_never_sent(self):
        private=self.profile['people'][0]['values'][0]
        reply=self.call('POST',SETTINGS,{'value':{**VALUE,'instructions':'Achte auf '+private+' und muster@example.org.'}})
        value=json.loads(reply.body);self.assertEqual((reply.status,value['privacy_stage']),(400,'instructions_private'))
        self.assertEqual(sorted(value['spots']),sorted([private,'muster@example.org']))
        self.assertIsNone(self.state.settings()['instructions'])
        # A rule added later also blocks an own prompt that was harmless before.
        self.choose(instructions='Projekt Nordwind beachten.');prepared=self.prepare()
        self.call('POST',RULES,{'values':['Nordwind'],'revision':self.read(RULES)['revision']})
        self.denied('instructions_private','POST',REVIEW,{'review_token':prepared['review_token'],'text':prepared['text']})
        self.denied('instructions_private','GET',REVIEW);self.assertEqual(self.model_calls,0)

    def test_instructions_about_private_fields_are_no_private_values(self):
        profile={'people':[{'values':['Klaus','Ute','Klaus Beispiel','Musterweg 1']}],'additional_values':['Nordwind']}
        for text in ('Kundennummer: weglassen','IBAN: nie nennen','Steuer-ID nicht nennen.','Geburtsdatum: nie, höchstens 5 Tags','Versicherungsnummer: nicht in den Titel, maximal 128 Zeichen',
                     'Kürze jede Klausel auf eine Minute Lesezeit.','Titel: JJJJ-MM-TT Betreff, zum Beispiel 2026-10-14 Rechnung Strom'):
            self.assertEqual(b.prompt_spots(text,profile),[],text)
        for text in ('Kundennummer: 4711 0815','IBAN: DE02 1203 0000 0000 2020 51','Geburtsdatum: 1.2.1980','Klaus ist der Vater','Klaus’ Rechnungen','für UTE','Kontakt: a@example.org','Projekt Nordwind','Wir wohnen Musterweg 1','Hauptstraße 5'):
            self.assertTrue(b.prompt_spots(text,profile),text)
        # Documents are masked as strictly as before.
        self.assertEqual(b.redact('Kundennummer: weglassen',self.profile)[0],'[PRIVATE]')

    def test_model_without_access_is_not_saved(self):
        checked=[];client=self.state.live.client;key=Path(self.tmp.name)/'key';key.write_text('synthetic\n')
        client.keys=type('Keys',(),{'active':lambda _:('paperless',key)})()
        client.check_key=lambda key,model:(checked.append((key,model)),'model')[1]
        self.denied('model_unavailable','POST',SETTINGS,{'value':{**VALUE,'model':'claude-opus-5-6'}})
        self.assertEqual((checked,self.state.settings()['model']),([('synthetic','claude-opus-5-6')],'claude-haiku-5-5'))
        self.choose(daily_limit=9);self.assertEqual(len(checked),1) # Unchanged model: no lookup.
        client.check_key=lambda *_:'unavailable';self.choose(model='claude-opus-5-6');self.assertEqual(self.state.settings()['model'],'claude-opus-5-6')

    def test_model_no_longer_offered_falls_back(self):
        with self.state.db:self.state.db.execute("INSERT INTO settings VALUES ('model','\"claude-former\"')")
        self.assertEqual(self.prepare()['model'],'Claude Haiku 5.5')

    def test_only_administrators_with_csrf_and_known_origin(self):
        body={SETTINGS:{'value':VALUE},PROFILE:{'people':[],'revision':'x'},RULES:{'values':[],'revision':'x'}}
        for path,value in body.items():
            self.denied('csrf','POST',path,value,{'X-CSRFToken':'d'*32})
            self.denied('origin','GET',path,None,{'Origin':'http://other.test'})
            self.denied('paperless_permission','GET',path,None,{'Cookie':'csrftoken='+'c'*32})
            self.denied('method','DELETE',path)
        self.transport.superuser=False
        for path,value in body.items():
            self.denied('privacy_administrator','GET',path);self.denied('privacy_administrator','POST',path,value)
        self.assertFalse([c for c in self.transport.calls if c[0]=='bridge'])

    def test_people_are_saved_privately_and_apply_at_once(self):
        value=self.read(PROFILE);self.assertEqual([p['id'] for p in value['people']],list(b.DEFAULT_PEOPLE))
        groups={c:[] for c in b.CATEGORIES};groups['names']=[' Ute Beispiel ','']
        person={'id':'ute','groups':groups,'legacy_values':[],'reviewed_categories':list(b.CATEGORIES)}
        saved=json.loads(self.call('POST',PROFILE,{'people':[person],'revision':value['revision']}).body)
        self.assertTrue(saved['complete']);self.assertEqual(saved['people'][0]['groups']['names'],['Ute Beispiel'])
        self.assertEqual(b.redact('Hallo Ute Beispiel',self.profile)[0],'Hallo [PRIVATE]')
        file=Path(self.tmp.name)/'privacy.json'
        self.assertEqual(json.loads(file.read_text()),self.profile);self.assertEqual(stat.S_IMODE(file.stat().st_mode),0o600)
        # A second window with the old state must not overwrite the first.
        self.denied('settings_changed','POST',PROFILE,{'people':[person],'revision':value['revision']})
        for people in ([],[person,person],[{**person,'id':'Ute B'}],[{**person,'reviewed_categories':['other']}],[{**person,'groups':{}}],[{**person,'groups':{**groups,'names':['x']}}],[person]*7,None):
            self.denied('settings_invalid','POST',PROFILE,{'people':people,'revision':saved['revision']})
        self.assertEqual(json.loads(file.read_text()),self.profile)
        # Private values travel to the Bridge only, never to Paperless.
        self.assertFalse([c for c in self.transport.calls if c[0]=='paperless' and 'Ute' in repr(c)])

    def test_profile_with_unticked_category_blocks_proposals(self):
        value=self.read(PROFILE);people=value['people'];people[0]['reviewed_categories'].pop()
        self.assertFalse(json.loads(self.call('POST',PROFILE,{'people':people,'revision':value['revision']}).body)['complete'])
        with self.assertRaises(Denied):self.prepare()
        self.assertEqual(self.model_calls,0)

    def test_rules_are_replaced_as_a_whole(self):
        first=self.read(RULES)
        saved=json.loads(self.call('POST',RULES,{'values':['Regel 1','Regel 2',''],'revision':first['revision']}).body)
        self.assertEqual(saved['values'],['Regel 1','Regel 2'])
        self.denied('settings_changed','POST',RULES,{'values':[],'revision':first['revision']})
        for values in (['x'],[5],['Regel 3']*201,'Regel 3',['[PRIVATE] x']):self.denied('settings_invalid','POST',RULES,{'values':values,'revision':saved['revision']})
        self.assertEqual(self.read(RULES)['values'],['Regel 1','Regel 2'])

    def test_limit_stops_before_token_and_model_and_counts_24_hours(self):
        self.state.save_settings({**VALUE,'daily_limit':1})
        prepared=self.prepare()
        with self.state.db:self.state.live.event(1,'text_approved_and_send_started')
        with self.assertRaises(PipelineError) as caught:self.native.state.live.check_limit()
        self.assertEqual(str(caught.exception),'daily_limit')
        body={'review_token':prepared['review_token'],'text':prepared['text']}
        with self.assertRaises(Denied):self.call('POST','/api/documents/900/privacy_review/',body)
        with self.assertRaises(Denied):self.prepare()
        self.assertEqual(self.state.db.execute('SELECT sum(consumed) FROM native_reviews').fetchone()[0],0)
        self.assertEqual((self.model_calls,self.state.live.row(900)[1]),(0,'text_review'))
        with self.state.db:self.state.db.execute("UPDATE live_events SET at='2020-01-01T00:00:00+00:00'")
        self.assertTrue(json.loads(self.call('POST','/api/documents/900/privacy_review/',body).body)['receipt'])
        self.assertEqual((self.model_calls,self.read(SETTINGS)['status']['calls']),(1,1))
        # The proposal already paid for stays available.
        self.assertTrue(self.prepare()['cached'])

    def test_document_hidden_from_the_technical_user_is_named_as_such(self):
        original=self.transport.request
        def hidden(status):
            def request(target,method,path,headers,body=None):
                if path=='/api/documents/900/' and headers.get('Authorization')=='Token '+'t'*40:return self.transport.reply({'detail':'x'},status)
                return original(target,method,path,headers,body)
            return request
        for status,code in ((404,'technical_access'),(403,'technical_access'),(401,'paperless_permission')):
            self.transport.request=hidden(status);self.denied(code,'GET','/api/documents/900/privacy_review/')
        self.assertEqual(self.model_calls,0)

    def test_limit_is_explained_by_the_gateway(self):
        self.transport.request=lambda target,*a:fixture.Reply.json({'error':'daily_limit'},423)
        with self.assertRaises(Denied) as caught:self.gateway.bridge('approve',900,'7')
        self.assertEqual((caught.exception.status,caught.exception.code),(429,'daily_limit'))

    def test_chosen_inbox_tag_replaces_the_former_protection(self):
        self.transport.workflows=[{'id':2,'name':'Synthetic workflow','enabled':True,'triggers':[{'type':3}],'actions':[{'type':2,'remove_tags':[64,77]}]}]
        self.state.save_settings({**VALUE,'inbox_tag':77})
        receipt,ready=self.save_ready();self.assertNotIn('workflow_tag_removals',ready)
        self.transport.workflow_removes=[64]
        reply=self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        self.assertEqual(reply.status,200);self.assertEqual(self.api.doc['tags'],[77,91])

    def test_vanished_inbox_tag_keeps_the_step_closed(self):
        self.transport.workflows=[{'id':2,'name':'Synthetic workflow','enabled':True,'triggers':[{'type':3}],'actions':[{'type':2,'remove_tags':[64,77]}]}]
        self.state.save_settings({**VALUE,'inbox_tag':77})
        receipt,ready=self.save_ready();self.transport.workflow_removes=[77]
        try:self.call('PATCH','/api/documents/900/',ready['changes'],{'X-Privacy-Receipt':receipt,'X-Privacy-Save':ready['save_token']})
        except Denied:pass
        self.assertEqual(self.state.live.row(900)[1],'native_save_uncertain')


if __name__=='__main__':unittest.main()
