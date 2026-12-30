"""Manual per-document cloud/PATCH workflow. Both external actions default off."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from contextlib import contextmanager
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pipeline import INTERNAL_HOST, PipelineError, NoRedirect, digest, source_digest, proposal, patch_plan, structured_message_request, parse_message, DEFAULT_MODEL, DEFAULT_INSTRUCTIONS

from first_page import redaction_only

class Policy:
    def __init__(self,cloud=False,write=False,activation=''):
        if type(cloud) is not bool or type(write) is not bool or (write and not cloud):
            raise PipelineError('invalid_live_policy')
        if cloud: uuid.UUID(activation)
        self.cloud,self.write,self.activation=cloud,write,activation

    @classmethod
    def environment(cls):
        values=[]
        for key in ('CLOUD_ENABLED','PAPERLESS_WRITE_ENABLED'):
            value=os.getenv(key,'false')
            if value not in ('true','false'): raise PipelineError('invalid_live_flag')
            values.append(value=='true')
        return cls(*values,os.getenv('LIVE_ACTIVATION_ID',''))


def post_digest(doc):
    value={key:doc.get(key) for key in ('id','added','content','title','tags','document_type','correspondent','created','owner','permissions')}
    value['tags']=sorted(value['tags'])
    if isinstance(value['created'],str): value['created']=value['created'][:10]
    return digest(value)


def safe_failure(error):
    if isinstance(error,urllib.error.HTTPError):
        return 'http_'+str(error.code) if type(error.code) is int and 100<=error.code<=599 else 'http_error'
    if isinstance(error,TimeoutError): return 'timeout'
    if isinstance(error,urllib.error.URLError): return 'connection_error'
    if isinstance(error,PipelineError) and str(error) in {'unexpected_model_response','model_output_truncated','model_refused','model_schema_failed','model_json_invalid','incomplete_model_response','unexpected_model_content','duplicate_json_key','proposal_schema','proposal_values','proposal_names','proposal_date'}:return str(error)
    if isinstance(error,(ValueError,KeyError,TypeError,PipelineError)): return 'invalid_response'
    return 'operation_failed'


KEY_SECRET='/run/secrets/anthropic_api_key'


class KeyFile:
    """Key maintained in Paperless. It outranks the read-only NAS secret."""
    def __init__(self,directory):self.path=Path(directory)/'anthropic_api_key'

    def active(self):
        # A symlink is never followed and never silently replaced.
        if self.path.is_symlink():raise PipelineError('api_key_file_invalid')
        return ('paperless',self.path) if self.path.is_file() else ('nas',Path(KEY_SECRET))

    def status(self):
        source,path=self.active()
        try:key=path.read_text().strip()
        except OSError:key=''
        # Only the ending leaves this process, to recognise the key in the Console.
        return {'source':source if key else None,'ending':key[-4:] if len(key)>=32 else ''}

    def save(self,key):
        self.active()
        handle,name=tempfile.mkstemp(prefix='.anthropic_api_key-',dir=self.path.parent) # Mode 0600.
        try:
            with os.fdopen(handle,'w') as stream:
                stream.write(key+'\n');stream.flush();os.fsync(stream.fileno())
            os.replace(name,self.path)
        except BaseException:
            Path(name).unlink(missing_ok=True);raise

    def remove(self):
        self.active();self.path.unlink(missing_ok=True)


def valid_key(value):
    return isinstance(value,str) and bool(re.fullmatch(r'sk-ant-[A-Za-z0-9_-]{25,500}',value)) and not value.startswith('sk-ant-admin')


class Client:
    def __init__(self,api,policy,keys=None):
        self.api,self.policy=api,policy
        self.keys=keys or KeyFile(os.getenv('STATE_DIR','/state'))

    def key_ready(self):return self.keys.status()['source'] is not None

    def check_key(self,key,model=DEFAULT_MODEL):
        """Read-only model lookup: no document data, no model call, no costs."""
        if not self.policy.cloud:return 'unchecked'
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        request=urllib.request.Request('https://api.anthropic.com/v1/models/'+model,headers={'Accept':'application/json','x-api-key':key,'anthropic-version':'2026-10-21'})
        try:
            with opener.open(request,timeout=15) as response:
                return 'valid' if json.loads(response.read(1000001)).get('type')=='model' else 'unavailable'
        except urllib.error.HTTPError as error:
            return {400:'workspace',401:'rejected',403:'rejected',404:'model'}.get(error.code,'unavailable')
        except Exception:return 'unavailable'

    def _request(self,url,method,payload,key_path,anthropic=False):
        key=Path(key_path).read_text().strip()
        if not key: raise PipelineError('secret_empty')
        headers={'Content-Type':'application/json','Accept':'application/json'}
        if anthropic:
            headers.update({'x-api-key':key,'anthropic-version':'2026-10-21'})
        else:
            headers['Host']=INTERNAL_HOST
            headers['Authorization']='Token '+key
            headers['Accept']='application/json; version=10'
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        request=urllib.request.Request(url,data=json.dumps(payload,ensure_ascii=False).encode(),headers=headers,method=method)
        with opener.open(request,timeout=75) as response:
            raw=response.read(1000001)
            if len(raw)>1000000: raise PipelineError('response_large')
            return json.loads(raw)

    def cloud(self,text,model=DEFAULT_MODEL,instructions=DEFAULT_INSTRUCTIONS):
        if not self.policy.cloud: raise PipelineError('cloud_disabled')
        body=structured_message_request(text,model,instructions)
        return parse_message(self._request('https://api.anthropic.com/v1/messages','POST',body,self.keys.active()[1],True))

    def patch(self,i,plan):
        if not self.policy.write: raise PipelineError('paperless_writes_disabled')
        if type(i) is not int or i<=0 or set(plan)-{'title','tags','document_type','correspondent','created'}:
            raise PipelineError('patch_allowlist')
        origin=urllib.parse.urlsplit(self.api.base)
        if origin.scheme not in ('http','https') or origin.path or origin.username or origin.password or origin.query or origin.fragment:
            raise PipelineError('invalid_paperless_origin')
        return self._request(self.api.base+'/api/documents/'+str(i)+'/','PATCH',plan,'/run/secrets/paperless_api_token')


class Workflow:
    COLUMNS='id,phase,source,profile,text,proposal,plan,catalog_hash,post_hash,error'
    def __init__(self,state,api,policy):
        self.state,self.api,self.policy=state,api,policy
        self.request=threading.local()
        self.client=Client(api,policy,KeyFile(state.directory))
        state.db.executescript('''CREATE TABLE IF NOT EXISTS live_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS live_jobs(id INTEGER PRIMARY KEY,phase TEXT NOT NULL,source TEXT NOT NULL,profile TEXT NOT NULL,text TEXT NOT NULL,proposal TEXT NOT NULL DEFAULT '{}',plan TEXT NOT NULL DEFAULT '{}',catalog_hash TEXT NOT NULL DEFAULT '',post_hash TEXT NOT NULL DEFAULT '',error TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS live_native_owners(id INTEGER PRIMARY KEY,actor TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS live_requests(id INTEGER PRIMARY KEY,request_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS live_events(seq INTEGER PRIMARY KEY,id INTEGER NOT NULL,action TEXT NOT NULL,at TEXT NOT NULL);''')
        with state.db:
            # A restart never silently repeats an external call.
            state.db.execute("UPDATE live_jobs SET phase='cloud_uncertain',error='restart_during_operation' WHERE phase='cloud_in_flight'")
            state.db.execute("UPDATE live_jobs SET phase='patch_uncertain',error='restart_during_operation' WHERE phase='patch_in_flight'")
            state.db.execute("UPDATE live_jobs SET phase='native_save_uncertain',error='restart_during_operation' WHERE phase='native_save_in_flight'")
        if policy.cloud:
            current=dict(state.db.execute('SELECT key,value FROM live_meta'))
            if current:
                if current.get('activation')!=policy.activation or current.get('origin')!=api.base:
                    raise PipelineError('activation_or_origin_changed')
            else:
                baseline=json.loads(state.meta()['manifest'])
                if baseline['origin']!=api.base: raise PipelineError('paperless_origin_changed')
                docs=api.documents()
                now=dt.datetime.now(dt.timezone.utc)
                if not api.server_time or abs((now-api.server_time).total_seconds())>60: raise PipelineError('clock_mismatch')
                snapshot={'activation':policy.activation,'origin':api.base,'cutoff':(max(now,api.server_time)+dt.timedelta(minutes=2)).isoformat(),'max_id':str(max([baseline['max_id']]+[d['id'] for d in docs])),'excluded_ids':json.dumps(sorted(d['id'] for d in docs))}
                with state.db: state.db.executemany('INSERT INTO live_meta VALUES (?,?)',snapshot.items())

    @property
    def source(self):
        """The verified snapshot of the current request, otherwise Paperless."""
        return getattr(self.request,'api',None) or self.api

    @contextmanager
    def reading(self,api):
        # Per thread: requests never see each other's snapshot and need no lock.
        before=getattr(self.request,'api',None);self.request.api=api
        try:yield
        finally:self.request.api=before

    def native_owner(self,i):
        row=self.state.db.execute('SELECT actor FROM live_native_owners WHERE id=?',(i,)).fetchone()
        return row[0] if row else None

    def event(self,i,action):
        self.state.db.execute('INSERT INTO live_events(id,action,at) VALUES (?,?,?)',(i,action,dt.datetime.now(dt.timezone.utc).isoformat()))

    def enroll(self,doc,text,profile_hash):
        if not self.policy.cloud: return
        meta=dict(self.state.db.execute('SELECT key,value FROM live_meta'))
        if doc['id']<=int(meta['max_id']) or dt.datetime.fromisoformat(doc['added'].replace('Z','+00:00'))<=dt.datetime.fromisoformat(meta['cutoff']): return
        self.state.db.execute('INSERT INTO live_jobs(id,phase,source,profile,text) VALUES (?,?,?,?,?)',(doc['id'],'text_review',source_digest(doc),profile_hash,text))
        self.event(doc['id'],'enrolled')

    def enroll_manual(self,doc,text,profile_hash,actor):
        if not self.policy.cloud:raise PipelineError('cloud_disabled')
        if type(doc.get('id')) is not int or doc['id']<=0 or not isinstance(actor,str) or not actor.isdecimal() or not 0<int(actor)<2**63:
            raise PipelineError('manual_document_not_eligible')
        i=doc['id']
        if self.state.db.execute('SELECT 1 FROM live_jobs WHERE id=?',(i,)).fetchone() or self.state.db.execute('SELECT 1 FROM live_events WHERE id=?',(i,)).fetchone():
            raise PipelineError('existing_live_document_no_retry')
        self.state.db.execute('INSERT INTO live_jobs(id,phase,source,profile,text) VALUES (?,?,?,?,?)',(i,'text_review',source_digest(doc),profile_hash,text))
        self.state.db.execute('INSERT INTO live_native_owners(id,actor) VALUES (?,?)',(i,actor))
        self.event(i,'enrolled_by_explicit_manual_request')

    def row(self,i):
        value=self.state.db.execute('SELECT '+self.COLUMNS+' FROM live_jobs WHERE id=?',(i,)).fetchone()
        if value is None: raise PipelineError('document_not_eligible')
        return value

    def current(self,i):
        value=next((doc for doc in self.source.documents() if doc['id']==i),None)
        if value is None: raise PipelineError('document_not_visible')
        return value

    def check(self,i,revision,profile_hash,phases):
        row=self.row(i)
        if row[1] not in phases or digest(row)!=revision or row[3]!=profile_hash: raise PipelineError('stale_form_or_profile')
        current=self.current(i)
        if source_digest(current)!=row[2]: raise PipelineError('document_changed')
        return row,current

    def recent_calls(self):
        since=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=24)).isoformat()
        return self.state.db.execute("SELECT count(*) FROM live_events WHERE action='text_approved_and_send_started' AND at>?",(since,)).fetchone()[0]

    def check_limit(self):
        # Started calls count, whatever became of them: each one may cost.
        if self.recent_calls()>=self.state.settings()['daily_limit']:raise PipelineError('daily_limit')

    def claim(self,i,phase,action):
        with self.state.db:
            self.state.db.execute('UPDATE live_jobs SET phase=?,error=? WHERE id=?',(phase,'',i))
            self.event(i,action)

    def failed(self,i,phase,error):
        with self.state.db:
            self.state.db.execute('UPDATE live_jobs SET phase=?,error=? WHERE id=?',(phase,safe_failure(error),i))
            self.event(i,phase)

    def send(self,i,revision,text,profile_hash,complete,sanitize,native_actor=None):
        self.transmit(i,text,self.begin_send(i,revision,text,profile_hash,complete,sanitize,native_actor))

    def begin_send(self,i,revision,text,profile_hash,complete,sanitize,native_actor=None,private=None):
        with self.state.mutex:
            if not self.policy.cloud: raise PipelineError('cloud_disabled')
            owner=self.native_owner(i)
            if owner is not None and owner!=native_actor: raise PipelineError('native_document_managed_in_paperless')
            row,_=self.check(i,revision,profile_hash,{'text_review'})
            if not self.state.has_page_scope(i,row[2]) or not redaction_only(text,row[4]):raise PipelineError('first_page_review_required')
            self.check_limit()
            if not complete or not isinstance(text,str) or not text.strip() or len(text)>50000 or sanitize(text)!=text:
                raise PipelineError('text_contains_known_private_values_or_incomplete_profile')
            request=self.model_request(private or (lambda value:sanitize(value)!=value))
            with self.state.db:
                self.state.db.execute('UPDATE live_jobs SET text=? WHERE id=?',(text,i))
                self.state.db.execute('INSERT OR REPLACE INTO live_requests VALUES (?,?)',(i,digest(request)))
            self.claim(i,'cloud_in_flight','text_approved_and_send_started')
            return request # Later changes to the settings never reach this call.

    def model_request(self,private):
        """Chosen model and prompt. An own prompt leaves with every document, so
        it must stay free of private values."""
        value=self.state.settings();own=value['instructions']
        if own is not None and private(own):raise PipelineError('instructions_private')
        return value['model'],own or DEFAULT_INSTRUCTIONS

    def request_changed(self,i):
        row=self.state.db.execute('SELECT request_hash FROM live_requests WHERE id=?',(i,)).fetchone()
        value=self.state.settings()
        return bool(row and row[0]!=digest((value['model'],value['instructions'] or DEFAULT_INSTRUCTIONS)))

    def transmit(self,i,text,request):
        # Only after begin_send. The durable claim keeps this document closed,
        # so the lock stays free for every other request while Claude answers.
        try:
            value=proposal(self.client.cloud(text,*request))
            with self.state.mutex,self.state.db:
                self.state.db.execute("UPDATE live_jobs SET phase='metadata_review',proposal=? WHERE id=?",(json.dumps(value,ensure_ascii=False),i))
                self.event(i,'cloud_response_validated')
        except Exception as error:
            with self.state.mutex:self.failed(i,'cloud_uncertain',error)
            raise PipelineError('cloud_outcome_uncertain_no_retry') from None

    def prepare_plan(self,i,revision,value,profile_hash):
        with self.state.mutex:
            if self.native_owner(i) is not None: raise PipelineError('native_document_managed_in_paperless')
            row,current=self.check(i,revision,profile_hash,{'metadata_review','patch_review'})
            catalogs=self.api.catalogs()
            plan=patch_plan(value,current,catalogs)
            expected=dict(current,**plan)
            with self.state.db:
                self.state.db.execute("UPDATE live_jobs SET phase='patch_review',proposal=?,plan=?,catalog_hash=?,post_hash=? WHERE id=?",(json.dumps(value,ensure_ascii=False),json.dumps(plan,ensure_ascii=False),digest(catalogs),post_digest(expected),i))
                self.event(i,'patch_preview_prepared')

    def edit_plan(self,i,revision,profile_hash):
        with self.state.mutex:
            self.check(i,revision,profile_hash,{'patch_review'})
            with self.state.db:
                self.state.db.execute("UPDATE live_jobs SET phase='metadata_review',plan='{}',catalog_hash='',post_hash='' WHERE id=?",(i,))
                self.event(i,'patch_preview_discarded')

    def apply(self,i,revision,profile_hash):
        with self.state.mutex:
            if not self.policy.write: raise PipelineError('paperless_writes_disabled')
            if self.native_owner(i) is not None: raise PipelineError('native_document_managed_in_paperless')
            row,current=self.check(i,revision,profile_hash,{'patch_review'})
            catalogs=self.api.catalogs()
            plan=json.loads(row[6])
            if digest(catalogs)!=row[7] or patch_plan(json.loads(row[5]),current,catalogs)!=plan:
                raise PipelineError('catalog_or_patch_changed')
            # Another fresh read immediately before dispatch; REST has no guaranteed CAS.
            if source_digest(self.current(i))!=row[2]: raise PipelineError('document_changed')
            self.claim(i,'patch_in_flight','metadata_approved_and_patch_started')
            try:
                self.client.patch(i,plan)
                if post_digest(self.current(i))!=row[8]: raise PipelineError('post_patch_state_differs')
                with self.state.db:
                    self.state.db.execute("UPDATE live_jobs SET phase='completed' WHERE id=?",(i,))
                    self.state.forget_text(i)
                    self.event(i,'patch_verified')
            except Exception as error:
                self.failed(i,'patch_uncertain',error)
                raise PipelineError('patch_outcome_uncertain_no_retry') from None

    def reconcile(self,i,revision):
        # Read-only reconciliation. Never repeats PATCH, even when no change is visible.
        with self.state.mutex:
            row=self.row(i)
            if row[1] not in ('patch_uncertain','native_save_uncertain') or digest(row)!=revision: raise PipelineError('not_reconcilable')
            matches=post_digest(self.current(i))==row[8]
            with self.state.db:
                if matches:
                    self.state.db.execute("UPDATE live_jobs SET phase='completed_verified',error='' WHERE id=?",(i,))
                    self.state.forget_text(i)
                self.event(i,'reconciliation_match' if matches else 'reconciliation_no_match')
            return matches
