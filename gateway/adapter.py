"""Authenticated Paperless REST adapter. Never invokes a model itself."""
from dataclasses import dataclass
import datetime as dt
import email.utils
import hashlib
import hmac
import http.client
from http.cookies import SimpleCookie
import json
import re
import secrets
import string
import threading
import unicodedata
import urllib.parse
from pathlib import Path

from pipeline import INTERNAL_HOST, source_digest

KEYS = ('id','added','modified','content','title','tags','document_type',
        'correspondent','created','owner','permissions')
STATUSES = {400,401,403,409,423,428,429,500,502,503,504}
CSRF_CHARS = string.ascii_letters + string.digits
VERSION = '0.13.1'
BRIDGE_REASONS = {
    'api_key_missing':(423,'Es ist kein Anthropic-Schlüssel hinterlegt. Ein Administrator kann ihn in Paperless unter „Privacy Bridge“ eintragen.'),
    'daily_limit':(429,'Die eingestellte Höchstzahl an Claude-Anfragen in 24 Stunden ist erreicht. Es wurde nichts gesendet. Ein Administrator kann sie in Paperless unter „Privacy Bridge“ ändern.'),
    'request_changed':(409,'Modell oder Prompt wurden inzwischen geändert. Es wurde nichts gesendet. Bitte „Vorschlagen“ erneut wählen.'),
    'instructions_private':(423,'Der eigene Prompt enthält private Angaben. Es wurde nichts gesendet. Ein Administrator kann ihn in Paperless unter „Privacy Bridge“ ändern.'),
    'save_uncertain':(409,'Die letzte Übernahme wurde nicht bestätigt. Bitte den Dokumentstand prüfen und den Vorgang unter „Vorschlagen“ neu beginnen.'),
    'cloud_uncertain':(409,'Der Ausgang der letzten KI-Anfrage ist unklar. Der Vorgang lässt sich unter „Vorschlagen“ neu beginnen.'),
    'review_outdated':(409,'Das Dokument oder die Einstellungen wurden seit dem letzten KI-Vorschlag geändert. Der Vorgang lässt sich unter „Vorschlagen“ neu beginnen.'),
    'already_completed':(409,'Für dieses Dokument wurde bereits ein KI-Vorschlag übernommen. Ein neuer lässt sich unter „Vorschlagen“ anfordern.'),
    'still_running':(409,'Für dieses Dokument läuft noch ein Vorgang.'),
}


class Denied(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(code)


def deny(status, code, message):
    raise Denied(status, code, message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            deny(400, 'duplicate_key', 'Mehrdeutige Anfrage abgewiesen.')
        result[key] = value
    return result


def decode(raw):
    try:
        return json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError):
        deny(400, 'invalid_json', 'Ungültige JSON-Anfrage.')


@dataclass
class Reply:
    status: int
    body: bytes
    headers: list

    @classmethod
    def json(cls, value, status=200, extra=()):
        return cls(status, json.dumps(value, ensure_ascii=False).encode(),
                   [('Content-Type','application/json'),('Cache-Control','no-store'), *extra])


class Transport:
    """Only two fixed Docker destinations; redirects are never followed."""
    def __init__(self, paperless='http://PaperlessNGX:8000',
                 bridge='http://paperless-privacy-bridge:8080'):
        self.destinations = {}
        for name, url, expected in (
            ('paperless', paperless, ('paperlessngx',8000)),
            ('bridge', bridge, ('paperless-privacy-bridge',8080)),
        ):
            parsed = urllib.parse.urlsplit(url)
            if (parsed.scheme != 'http' or parsed.path or parsed.query or parsed.fragment
                    or parsed.username or parsed.password
                    or (parsed.hostname, parsed.port) != expected):
                raise ValueError('unapproved_internal_destination')
            self.destinations[name] = parsed

    def request(self, target, method, path, headers, body=None):
        if not path.startswith('/') or '\\' in path or '\r' in path or '\n' in path:
            raise ValueError('invalid_internal_path')
        parsed = self.destinations[target]
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port,
                                                timeout=90 if target=='bridge' else 30)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(8_000_001)
            if len(raw) > 8_000_000:
                raise ValueError('response_too_large')
            if 300 <= response.status < 400:
                raise ValueError('internal_redirect_refused')
            return Reply(response.status, raw, response.getheaders())
        finally:
            connection.close()


class Gateway:
    def __init__(self, transport=None, *, public_origins=(), technical_key=None,
                 bridge_key=None):
        self.transport = transport or Transport()
        self.origins = frozenset(public_origins)
        if not self.origins or any(
            urllib.parse.urlsplit(o).scheme not in ('http','https')
            or urllib.parse.urlsplit(o).path or urllib.parse.urlsplit(o).username
            or urllib.parse.urlsplit(o).query or urllib.parse.urlsplit(o).fragment
            for o in self.origins
        ):
            raise ValueError('explicit_public_origins_required')
        self.authorities = {urllib.parse.urlsplit(o).netloc for o in self.origins}
        self.technical_key = technical_key or (
            lambda: Path('/run/secrets/paperless_api_token').read_text().strip())
        self.bridge_key = bridge_key or (
            lambda: Path('/run/secrets/native_bridge_token').read_text().strip())
        # Serialises writes per document; other documents never wait.
        self.write_locks = tuple(threading.Lock() for _ in range(64))

    @staticmethod
    def headers(headers):
        return {key.lower(): value for key,value in headers.items()}

    def boundary(self, headers):
        if headers.get('host') not in self.authorities:
            deny(403,'host','Nicht freigegebene Zugriffsadresse.')
        origin = headers.get('origin')
        if origin and (origin not in self.origins
                       or urllib.parse.urlsplit(origin).netloc != headers['host']):
            deny(403,'origin','Fremder Ursprung abgewiesen.')

    @staticmethod
    def csrf_secret(token):
        if not isinstance(token,str) or len(token) not in (32,64) or any(c not in CSRF_CHARS for c in token):
            deny(403,'csrf','Ungültige Browserfreigabe. Bitte die Seite neu laden.')
        if len(token)==32:
            return token
        return ''.join(CSRF_CHARS[(CSRF_CHARS.index(c)-CSRF_CHARS.index(m)) % len(CSRF_CHARS)]
                       for m,c in zip(token[:32],token[32:]))

    def cookie(self, headers):
        try:
            cookies=SimpleCookie();cookies.load(headers.get('cookie',''))
            return cookies['csrftoken'].value if 'csrftoken' in cookies else None
        except Exception:
            deny(403,'csrf','Ungültige Browserfreigabe.')

    def browser_token(self, headers):
        token=self.cookie(headers)
        if token:
            self.csrf_secret(token);return token,[]
        token=''.join(secrets.choice(CSRF_CHARS) for _ in range(32))
        secure='; Secure' if 'https://'+headers['host'] in self.origins else ''
        return token,[('Set-Cookie','csrftoken='+token+'; Path=/; SameSite=Lax'+secure)]

    def api_key(self, method, headers, raw):
        if method not in ('GET','POST','DELETE'):deny(405,'method','Methode nicht unterstützt.')
        account,_=self.account(headers)
        if account['user'].get('is_superuser') is not True:
            deny(403,'privacy_administrator','Den Anthropic-Schlüssel dürfen nur Paperless-Administratoren verwalten.')
        extra=[];fields={}
        if method!='GET':self.csrf(headers)
        if method=='POST':
            fields=decode(raw)
            if not isinstance(fields,dict) or set(fields)!={'key'} or not isinstance(fields['key'],str) or len(fields['key'])>1000:
                deny(400,'api_key_format','Ungültige Eingabe. Es wurde nichts gespeichert.')
        operation={'GET':'api-key-status','POST':'api-key-save','DELETE':'api-key-remove'}[method]
        value=self.bridge(operation,None,str(account['user']['id']),**fields)
        errors={'format':(400,'api_key_format','Das ist kein gültiger Anthropic-API-Schlüssel.'),
                'rejected':(409,'api_key_rejected','Anthropic hat den Schlüssel abgelehnt.'),
                'workspace':(409,'api_key_workspace','Der Schlüssel ist keinem Arbeitsbereich fest zugeordnet.'),
                'model':(409,'api_key_model','Der Schlüssel hat keinen Zugriff auf das verwendete Modell.'),
                'unavailable':(503,'api_key_unavailable','Der Schlüssel konnte nicht geprüft werden.')}
        if value.get('result') in errors:deny(*errors[value['result']])
        if value.get('result') not in ('ok','valid','unchecked') or value.get('source') not in ('paperless','nas',None) or not isinstance(value.get('ending'),str) or len(value['ending'])>4:
            deny(503,'bridge_contract','Die lokale Antwort ist nicht kompatibel.')
        result={key:value[key] for key in ('result','source','ending')}
        if method=='GET':result['csrf_token'],extra=self.browser_token(headers)
        return Reply.json(result,extra=extra)

    def administration(self, area, method, headers, raw):
        """Settings menu; every value stays between browser and Bridge."""
        if method not in ('GET','POST'):deny(405,'method','Methode nicht unterstützt.')
        account,_=self.account(headers)
        if account['user'].get('is_superuser') is not True:
            deny(403,'privacy_administrator','Die Einstellungen dürfen nur Paperless-Administratoren verwalten.')
        actor=str(account['user']['id']);extra=[];fields={}
        if method=='POST':
            self.csrf(headers);fields=decode(raw)
            expected={'settings':{'value'},'profile':{'people','revision'},'rules':{'values','revision'}}[area]
            if not isinstance(fields,dict) or set(fields)!=expected:
                deny(400,'settings_invalid','Ungültige Eingabe. Es wurde nichts gespeichert.')
        tags=[]
        if area=='settings':
            tags=[{'id':v['id'],'name':v['name']} for v in self.catalog('tags',headers)]
            chosen=fields['value'].get('inbox_tag') if isinstance(fields.get('value'),dict) else None
            if chosen is not None and chosen not in [v['id'] for v in tags]:
                deny(400,'settings_invalid','Das gewählte Tag ist nicht vorhanden. Es wurde nichts gespeichert.')
        value=self.bridge(area+('-read' if method=='GET' else '-save'),None,actor,**fields)
        if value.get('result')=='changed':
            deny(409,'settings_changed','Die Angaben wurden inzwischen an anderer Stelle geändert. Es wurde nichts gespeichert.')
        if value.get('result')=='private':
            # Same form as a refusal, plus the spots for the person typing.
            return Reply.json({'privacy':['Der Prompt enthält private Angaben. Es wurde nichts gespeichert.'],'privacy_stage':'instructions_private','spots':value.get('spots')},400)
        if value.get('result')=='model':
            deny(409,'model_unavailable','Der Schlüssel hat keinen Zugriff auf dieses Modell. Es wurde nichts gespeichert.')
        if value.get('result')=='invalid':
            deny(400,'settings_invalid','Ungültige Eingabe. Es wurde nichts gespeichert.')
        if value.get('result')!='ok':deny(503,'bridge_contract','Die lokale Antwort ist nicht kompatibel.')
        if area=='settings':value['tags']=tags
        if method=='GET':value['csrf_token'],extra=self.browser_token(headers)
        return Reply.json(value,extra=extra)

    def csrf(self, headers):
        # Authentication is checked separately against Paperless before any
        # stateful operation. Only its explicit API Token scheme skips CSRF.
        if re.fullmatch(r'Token [A-Za-z0-9]{20,512}',headers.get('authorization','')):
            return
        cookie=self.csrf_secret(self.cookie(headers))
        token=self.csrf_secret(headers.get('x-csrftoken'))
        if not hmac.compare_digest(cookie,token):
            deny(403,'csrf','Die Browserfreigabe stimmt nicht überein.')

    @staticmethod
    def credentials(headers):
        result={'Accept':'application/json; version=10','Content-Type':'application/json'}
        for source,target in [('cookie','Cookie'),('authorization','Authorization'),
                              ('x-csrftoken','X-CSRFToken'),('host','Host')]:
            if source in headers:
                result[target]=headers[source]
        # Verify an explicit token on its own. A valid browser session must
        # never make an invalid token appear authenticated and skip CSRF.
        if 'Authorization' in result:
            result.pop('Cookie',None)
        return result

    @classmethod
    def passthrough_credentials(cls, headers):
        result=cls.credentials(headers)
        # Ordinary Paperless UI responses must retain the frontend's API
        # negotiation. Only the independent adapter itself is pinned to v10.
        result['Accept']=headers.get('accept','application/json')
        return result

    def request(self, target, method, path, headers, body=None):
        try:
            return self.transport.request(target,method,path,headers,body)
        except Denied:
            raise
        except Exception:
            deny(503,'internal_unavailable',
                 'Die lokale KI-Anbindung ist nicht erreichbar oder nicht kompatibel. Es erfolgt keine automatische Wiederholung.')

    def api(self, method, path, headers, value=None):
        reply=self.request('paperless',method,path,self.credentials(headers),
                           json.dumps(value,ensure_ascii=False).encode() if value is not None else None)
        if reply.status in (401,403,404):
            deny(reply.status,'paperless_permission','Keine ausreichende Dokumentberechtigung oder Dokument nicht verfügbar.')
        if not 200<=reply.status<300:
            deny(503,'paperless_api_contract','Die Paperless-Schnittstelle ist nicht kompatibel oder hat die Anfrage abgewiesen.')
        try:
            result=decode(reply.body)
        except Denied:
            deny(503,'paperless_api_contract','Die Paperless-Schnittstelle liefert kein unterstütztes Antwortformat.')
        return result,reply

    def account(self, headers):
        settings,reply=self.api('GET','/api/ui_settings/',headers)
        try:
            actor=settings['user']['id'];roles=settings['permissions']
            valid=type(actor) is int and 0<actor<2**63 and isinstance(roles,list)
        except (KeyError,TypeError):
            valid=False
        if not valid:
            deny(503,'paperless_api_contract','Die Benutzer-Schnittstelle hat sich geändert. KI bleibt bis zur Prüfung gesperrt.')
        return settings,reply

    def identity(self, i, headers, *, administrator=False):
        account,_=self.account(headers)
        if administrator and account['user'].get('is_superuser') is not True:
            deny(403,'privacy_administrator','Dauerhafte Maskierungsregeln dürfen nur Paperless-Administratoren ergänzen.')
        if 'change_document' not in account['permissions']:
            deny(403,'change_permission','Keine Dokument-Bearbeitungsberechtigung.')
        doc,reply=self.api('GET',f'/api/documents/{i}/',headers)
        if (not isinstance(doc,dict) or doc.get('id')!=i
                or type(doc.get('user_can_change')) is not bool):
            deny(503,'paperless_api_contract','Die Dokument-Schnittstelle hat sich geändert. KI bleibt gesperrt.')
        if doc['user_can_change'] is not True:
            deny(403,'object_permission','Keine Bearbeitungsberechtigung für dieses Dokument.')
        return str(account['user']['id']),doc,reply

    @staticmethod
    def canonical(doc):
        if (not isinstance(doc.get('content'),str) or len(doc['content'])>500000
                or not isinstance(doc.get('tags'),list)
                or any(type(x) is not int or x<=0 for x in doc['tags'])
                or not all(key in doc for key in KEYS if key!='permissions')
                or doc.get('root_document') is not None):
            deny(503,'paperless_api_contract','Nicht unterstützte Dokument-Darstellung. KI bleibt gesperrt.')
        return {key:doc.get(key) for key in KEYS}

    def snapshot(self, i, doc, reply):
        technical_headers={'host':INTERNAL_HOST,'authorization':'Token '+self.technical_key()}
        try:technical,_=self.api('GET',f'/api/documents/{i}/',technical_headers)
        except Denied as error:
            # Paperless answers 404 for documents this account may not see. The
            # person asking has access, so the message must name the other one.
            if error.status not in (403,404):raise
            deny(423,'technical_access','Dem technischen Nutzer fehlt das Recht, dieses Dokument anzuzeigen und zu bearbeiten.')
        # The minimal service account has no UI-settings permission. DRF's
        # document OPTIONS metadata includes PUT only after checking the actual
        # global and object update permissions, without performing a write.
        metadata,_=self.api('OPTIONS',f'/api/documents/{i}/',technical_headers)
        if (not isinstance(metadata,dict)
                or not isinstance(metadata.get('actions',{}).get('PUT'),dict)
                or technical.get('user_can_change') is not True):
            deny(423,'technical_access','Dem technischen Nutzer fehlt Anzeige oder Bearbeitung des Dokuments.')
        if source_digest(self.canonical(doc))!=source_digest(self.canonical(technical)):
            deny(409,'changed','Das Dokument wurde inzwischen geändert. Bitte erneut öffnen.')
        try:
            date=next(v for k,v in reply.headers if k.lower()=='date')
            clock=email.utils.parsedate_to_datetime(date).astimezone(dt.timezone.utc)
            if abs((clock-dt.datetime.now(dt.timezone.utc)).total_seconds())>60:
                raise ValueError('clock')
        except Exception:
            deny(503,'server_clock','Die Paperless-Serverzeit konnte nicht sicher geprüft werden.')
        return {'document':self.canonical(doc),'server_time':clock.isoformat(),
                'technical_allowed':True}

    def bridge(self, operation, i, actor, snapshot=None, **extra):
        reply=self.request('bridge','POST','/native/'+operation,
            {'Authorization':'Bearer '+self.bridge_key(),'Content-Type':'application/json'},
            json.dumps({'document_id':i,'actor':actor,'snapshot':snapshot,**extra},ensure_ascii=False).encode())
        if reply.status!=200:
            if reply.status==423 and decode(reply.body).get('error')=='first_page_unavailable':
                deny(423,'first_page','Seite 1 konnte nicht sicher aus dem PDF gelesen werden. Es wird kein Gesamttext angezeigt oder gesendet. Eine durchsuchbare PDF-Fassung ist erforderlich.')
            reason=decode(reply.body).get('error') if reply.status==423 else None
            if isinstance(reason,str) and reason in BRIDGE_REASONS:
                deny(BRIDGE_REASONS[reason][0],reason,BRIDGE_REASONS[reason][1])
            deny(503,'bridge_operation','Die lokale Freigabe ist nicht verfügbar oder der Ausgang ist unklar. Keine automatische Wiederholung.')
        try:
            value=decode(reply.body)
            if not isinstance(value,dict):raise ValueError('object')
            return value
        except Exception:
            deny(503,'bridge_contract','Die lokale Freigabeantwort ist nicht kompatibel.')

    def catalog(self, kind, headers):
        values=[];count=None
        for page in range(1,10001):
            data,_=self.api('GET',f'/api/{kind}/?page={page}&page_size=100&ordering=id',headers)
            if not isinstance(data,dict) or type(data.get('count')) is not int or not isinstance(data.get('results'),list):
                deny(503,'catalog_contract','Die Metadaten-Schnittstelle hat sich geändert.')
            if count is None:count=data['count']
            if data['count']!=count:
                deny(409,'catalog_changed','Die verfügbaren Metadaten wurden inzwischen geändert.')
            values.extend(data['results'])
            if not data.get('next'):break
        else:deny(503,'catalog_limit','Metadatenliste zu groß.')
        if len(values)!=count or any(type(v.get('id')) is not int or not isinstance(v.get('name'),str) for v in values):
            deny(503,'catalog_contract','Keine vollständige Metadatenliste verfügbar.')
        if len({v['id'] for v in values})!=len(values):
            deny(503,'catalog_contract','Mehrdeutige Metadatenliste.')
        return values

    @staticmethod
    def resolve(names, values):
        selected=[];unmatched=[]
        def normalized(value):
            return tuple(re.findall(r'[^\W_]+',unicodedata.normalize('NFKC',value).casefold()))
        for name in names:
            matches=[v['id'] for v in values if v['name'].casefold()==name.casefold()]
            if not matches:
                key=normalized(name)
                if key:matches=[v['id'] for v in values if normalized(v['name'])==key]
            if len(matches)==1:
                if matches[0] not in selected:selected.append(matches[0])
            elif name not in unmatched:unmatched.append(name)
        return selected,unmatched

    def workflow_tag_removals(self,doc,headers):
        account,_=self.account(headers)
        if account['user'].get('is_superuser') is not True and 'view_workflow' not in account.get('permissions',[]):return []
        try:workflows=self.catalog('workflows',headers)
        except Denied:return [] # No new permission grant: strict checking remains.
        allowed=set()
        for workflow in workflows:
            if workflow.get('enabled') is not True:continue
            triggers=workflow.get('triggers');actions=workflow.get('actions')
            if not isinstance(triggers,list) or not isinstance(actions,list):continue
            if not any(isinstance(t,dict) and t.get('type')==3 for t in triggers):continue
            for action in actions:
                if not isinstance(action,dict) or action.get('type')!=2 or action.get('remove_all_tags'):continue
                tags=action.get('remove_tags')
                if isinstance(tags,list) and all(type(v) is int and v>0 for v in tags):allowed.update(tags)
        return sorted(allowed&set(doc['tags']))[:100]

    def preview(self, i, changes, doc, headers):
        if not isinstance(changes,dict):deny(400,'changes','Ungültige Änderungen.')
        changes=dict(changes)
        if 'remove_inbox_tags' in changes:
            if type(changes.pop('remove_inbox_tags')) is not bool:deny(400,'changes','Ungültige Tag-Einstellung.')
        if (set(changes)-{'id','title','created','tags','document_type','correspondent'}
                or type(changes.get('id')) is not int or changes['id']!=i):
            deny(400,'fields','KI darf nur Titel, Datum, Tags, Typ und Korrespondent ändern.')
        display=[]
        if 'title' in changes:
            title=changes['title']
            if not isinstance(title,str) or not 1<=len(title.strip())<=128 or any(ord(c)<32 for c in title):
                deny(400,'title','Ungültiger Titel.')
            display.append({'label':'Titel','value':title})
        if 'created' in changes:
            value=changes['created']
            try:
                if not isinstance(value,str) or len(value)>40:raise ValueError('date')
                dt.datetime.fromisoformat(value.replace('Z','+00:00'))
            except ValueError:deny(400,'date','Ungültiges Dokumentdatum.')
            display.append({'label':'Dokumentdatum','value':value})
        for field,kind,label in [('tags','tags','Schlagwörter'),('document_type','document_types','Dokumenttyp'),('correspondent','correspondents','Korrespondent')]:
            if field not in changes:continue
            ids=changes[field] if field=='tags' else ([] if changes[field] is None else [changes[field]])
            if not isinstance(ids,list) or any(type(x) is not int or x<=0 for x in ids):
                deny(400,'metadata_ids','Ungültige Metadaten-Auswahl.')
            values={v['id']:v for v in self.catalog(kind,headers)}
            existing=set(doc['tags']) if field=='tags' else set()
            if set(ids)-set(values)-existing:
                deny(403,'metadata_permission','Metadaten nicht sichtbar oder nicht mehr vorhanden.')
            if field=='tags':
                tags=set(ids)|existing
                for initial in set(ids)-existing:
                    tag=initial;lineage=set()
                    while tag is not None:
                        if tag in lineage:
                            deny(409,'tag_hierarchy','Tag-Hierarchie ist nicht eindeutig prüfbar.')
                        lineage.add(tag)
                        if tag not in values:
                            if tag in existing:break
                            deny(403,'tag_parent','Übergeordnetes Tag ist nicht sichtbar.')
                        tags.add(tag)
                        parent=values[tag].get('parent')
                        if parent is not None and (type(parent) is not int or parent<=0):
                            deny(409,'tag_hierarchy','Tag-Hierarchie ist nicht eindeutig prüfbar.')
                        tag=parent
                changes[field]=sorted(tags)
                rendered=', '.join(values[x]['name'] if x in values else 'Vorhandenes Schlagwort' for x in changes[field])
            else:
                rendered=values[ids[0]]['name'] if ids else '(leer)'
            display.append({'label':label,'value':rendered})
        return changes,display

    def failure_marker(self, headers, stages):
        marker=headers.get('x-privacy-flow-failure','')
        stage,sep,code=marker.partition(':')
        if sep and stage in stages and code.isdecimal() and int(code) in STATUSES:
            message=('Vorgang abgebrochen. Es wurde keine Übernahme gestartet.' if 'cancel' in stage
                     else 'Die lokale Freigabe konnte nicht abgeschlossen werden. Keine automatische Wiederholung.')
            return Reply.json({'privacy':[message],'privacy_stage':stage},int(code))
        return None

    def handle(self, method, path, headers, raw=b''):
        headers=self.headers(headers);self.boundary(headers)
        parsed=urllib.parse.urlsplit(path)
        if parsed.scheme or parsed.netloc:deny(400,'path','Ungültiger Anfragepfad.')
        path=urllib.parse.unquote(parsed.path)
        if path=='/healthz' and method=='GET':
            data,_=self.api('GET','/api/documents/?page_size=1',
                            {'host':INTERNAL_HOST,'authorization':'Token '+self.technical_key()})
            if not isinstance(data,dict) or not isinstance(data.get('results'),list) or type(data.get('count')) is not int:
                deny(503,'paperless_api_contract','Die Dokument-Schnittstelle hat sich geändert.')
            # Object edit permission is checked at every actual review. A
            # read-only old document must not make the entire adapter unhealthy.
            if data['results'] and type(data['results'][0].get('user_can_change')) is not bool:
                deny(503,'paperless_api_contract','Die Berechtigungs-Schnittstelle hat sich geändert.')
            return Reply.json({'ready':True,'api_compatible':True})
        if path=='/privacy-bridge/api-key':return self.api_key(method,headers,raw)
        if path in ('/privacy-bridge/settings','/privacy-bridge/profile','/privacy-bridge/rules'):
            return self.administration(path.rsplit('/',1)[1],method,headers,raw)
        if path=='/api/ui_settings/' and method=='GET':
            reply=self.request('paperless','GET',self.request_path(parsed),self.passthrough_credentials(headers))
            if not 200<=reply.status<300:return reply
            account=decode(reply.body)
            if not isinstance(account,dict) or not isinstance(account.get('settings'),dict):
                deny(503,'paperless_ui_contract','Die Paperless-Oberfläche hat sich geändert. Bitte die KI-Anbindung prüfen.')
            editing=account['settings'].get('document_editing') or {}
            if not isinstance(editing,dict):
                deny(503,'paperless_ui_contract','Die Dokument-Einstellungen sind nicht kompatibel.')
            # SettingsService removes the prefix, splits colons and converts
            # hyphens to underscores. Flat keys are ignored by the real editor.
            account['settings']['document_editing']={**editing,'auto_suggest':False,'suggestion_source':'ai'}
            account['settings'].pop('general-settings:document-editing:auto-suggest',None)
            account['settings'].pop('general-settings:document-editing:suggestion-source',None)
            # The editor offers AI proposals only with this flag. They always end
            # at this gateway, so Paperless' own AI may stay switched off. The
            # header lets the page hide the chat, which needs that own AI.
            own=account['settings'].get('ai_enabled') is True
            account['settings']['ai_enabled']=True
            extra=[(k,v) for k,v in reply.headers if k.lower()=='set-cookie']
            return Reply.json(account,extra=[*extra,('X-Privacy-Paperless-AI','on' if own else 'off')])
        match=re.fullmatch(r'/api/documents/([1-9][0-9]{0,18})/(privacy_review|privacy_exclusion|ai_suggestions|privacy_save_review)/?',path)
        if match:
            i=int(match[1]);operation=match[2]
            expected={'privacy_review':{'GET','POST'},'privacy_exclusion':{'POST'},'ai_suggestions':{'GET'},'privacy_save_review':{'POST'}}
            if method not in expected[operation]:deny(405,'method','Methode nicht unterstützt.')
            actor,doc,reply=self.identity(i,headers,administrator=operation=='privacy_exclusion')
            if operation=='ai_suggestions':
                failure=self.failure_marker(headers,{'prepare','approve','cancel','browser'})
                if failure:return failure
            if method=='POST':self.csrf(headers)
            snapshot=self.snapshot(i,doc,reply)
            if operation=='privacy_exclusion':
                body=decode(raw)
                if not isinstance(body,dict) or set(body)!={'review_token','text','value'} or not isinstance(body['text'],str) or not 0<len(body['text'])<=50000 or not isinstance(body['value'],str) or not 2<=len(body['value'])<=1000:
                    deny(400,'exclusion_selection','Bitte eine private Textstelle mit mindestens zwei Zeichen markieren.')
                return Reply.json(self.bridge('remember',i,actor,snapshot,**body))
            if operation=='privacy_review':
                if method=='GET':
                    value=self.bridge('prepare',i,actor,snapshot)
                    value['can_remember_exclusions']=self.account(headers)[0]['user'].get('is_superuser') is True
                    value['csrf_token'],extra=self.browser_token(headers)
                    return Reply.json(value,extra=extra)
                body=decode(raw)
                if isinstance(body,dict) and set(body)=={'restart'} and isinstance(body['restart'],str):
                    return Reply.json(self.bridge('restart',i,actor,snapshot,reason=body['restart']))
                if not isinstance(body,dict) or set(body)!={'review_token','text'} or not isinstance(body['text'],str) or not 0<len(body['text'])<=50000:
                    deny(400,'review','Ungültige Textfreigabe.')
                return Reply.json(self.bridge('approve',i,actor,snapshot,**body))
            if operation=='ai_suggestions':
                receipt=headers.get('x-privacy-receipt','')
                if len(receipt)!=43:deny(428,'receipt','Vor dem KI-Vorschlag muss der bereinigte Text bestätigt werden.')
                value=self.bridge('result',i,actor,snapshot,receipt=receipt)['proposal']
                result={'title':value['title'],'storage_paths':[],'suggested_storage_paths':[],
                        'dates':[value['created']] if value['created'] else []}
                for field,kind in [('tags','tags'),('document_type','document_types'),('correspondent','correspondents')]:
                    names=value[field] if field=='tags' else ([value[field]] if value[field] else [])
                    result[kind],result['suggested_'+kind]=self.resolve(names,self.catalog(kind,headers))
                return Reply.json(result)
            body=decode(raw)
            if not isinstance(body,dict) or set(body)!={'receipt','changes'} or not isinstance(body['receipt'],str) or len(body['receipt'])!=43:
                deny(400,'save_preview','Ungültige Speicherfreigabe.')
            self.bridge('result',i,actor,snapshot,receipt=body['receipt'])
            changes,display=self.preview(i,body['changes'],doc,headers)
            result=self.bridge('prepare-save',i,actor,snapshot,receipt=body['receipt'],changes=changes,
                               workflow_tag_removals=self.workflow_tag_removals(doc,headers))
            allowed=result.pop('workflow_tag_removals',[]) # Never the inbox tag.
            if allowed:
                names={v['id']:v['name'] for v in self.catalog('tags',headers)}
                display.append({'label':'Bestehende Workflows dürfen entfernen','value':', '.join(names.get(v,'Tag-ID '+str(v)) for v in allowed)})
            result['preview']=display
            return Reply.json(result)
        match=re.fullmatch(r'/api/documents/([1-9][0-9]{0,18})/?',path)
        if match and method in ('PATCH','PUT'):
            i=int(match[1])
            with self.write_locks[i%len(self.write_locks)]:
                self.csrf(headers)
                actor,doc,reply=self.identity(i,headers)
                failure=self.failure_marker(headers,{'save-prepare','save-cancel','save-write','browser'})
                if failure:return failure
                receipt=headers.get('x-privacy-receipt','')
                if not receipt:
                    policy=self.bridge('write-policy',i,actor)
                    if policy.get('requires_receipt') is not False:
                        deny(428,'receipt','Ein KI-Vorgang zu diesem Dokument ist noch offen. Bitte „Vorschlagen“ wählen und ihn dort abschließen oder neu beginnen. Es wurde nichts gespeichert.')
                    manual_after_ai=headers.get('x-privacy-manual-after-ai')=='1'
                    if manual_after_ai and policy.get('completed_ai_step') is not True:
                        deny(409,'manual_save_context','Der KI-Speicherschritt ist noch nicht bestätigt. Manuelle Zusatzänderungen wurden nicht gestartet.')
                    try:response=self.request('paperless',method,self.request_path(parsed),self.passthrough_credentials(headers),raw)
                    except Exception:
                        if manual_after_ai:deny(409,'manual_save_uncertain','Der KI-Schritt ist abgeschlossen. Manuelle Zusatzänderungen konnten nicht bestätigt werden. Bitte Dokumentstand prüfen; keine automatische Wiederholung.')
                        raise
                    if manual_after_ai and not 200<=response.status<300:
                        return Reply.json({'privacy':['Der KI-Schritt ist abgeschlossen. Die zusätzlichen manuellen Änderungen wurden nicht bestätigt. Bitte Felder und Dokumentstand prüfen; keine automatische Wiederholung.'],'privacy_stage':'manual-save'},response.status)
                    return response
                token=headers.get('x-privacy-save','')
                if method!='PATCH' or len(receipt)!=43 or len(token)!=43:
                    deny(428,'save_token','Speichern benötigt die zweite ausdrückliche Bestätigung.')
                snapshot=self.snapshot(i,doc,reply)
                changes,_=self.preview(i,decode(raw),doc,headers)
                self.bridge('claim-save',i,actor,snapshot,receipt=receipt,save_token=token,changes=changes)
                try:
                    _,fresh,_=self.identity(i,headers)
                    if source_digest(self.canonical(fresh))!=source_digest(self.canonical(doc)):
                        raise ValueError('changed_before_dispatch')
                    metadata={k:v for k,v in changes.items() if k not in ('id','tags')}
                    if metadata:self.api('PATCH',f'/api/documents/{i}/',headers,metadata)
                    additions=sorted(set(changes.get('tags',[]))-set(doc['tags']))
                    if additions:
                        self.api('POST','/api/documents/bulk_edit/',headers,
                                 {'documents':[i],'method':'modify_tags',
                                  'parameters':{'add_tags':additions,'remove_tags':[]}})
                    _,current,current_reply=self.identity(i,headers)
                    current_snapshot=self.snapshot(i,current,current_reply)
                    result=self.bridge('saved',i,actor,current_snapshot,save_token=token,success=True)
                    if result.get('verified') is not True:raise ValueError('not_verified')
                    response=self.request('paperless','GET',f'/api/documents/{i}/',self.passthrough_credentials(headers))
                    response.headers.extend([('X-Privacy-Save-Status','verified'),('Cache-Control','no-store')])
                    return response
                except Exception:
                    try:self.bridge('saved',i,actor,snapshot,save_token=token,success=False)
                    except Exception:pass
                    deny(409,'write_uncertain','Übernahme angehalten oder teilweise erfolgt. Bitte Dokumentstand prüfen; keine automatische Wiederholung.')
        deny(404,'route','Nicht unterstützte KI-Schnittstelle.')

    @staticmethod
    def request_path(parsed):
        return parsed.path+('?' + parsed.query if parsed.query else '')
