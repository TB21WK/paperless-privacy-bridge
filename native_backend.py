"""Trusted Paperless-to-Bridge adapter. Never accepts an LLM prompt or file."""
import hashlib
import hmac
import json
import secrets
import threading
import time
import datetime as dt
from contextlib import contextmanager, nullcontext
from pipeline import MODELS, DEFAULT_INSTRUCTIONS, FIXED_INSTRUCTIONS, MAX_INSTRUCTIONS, PipelineError, digest, source_digest, proposal
from live import post_digest, valid_key
from first_page import redaction_only

# Codes that may leave the Bridge so the dialog can name the cause.
RESTARTABLE=('save_uncertain','cloud_uncertain','review_outdated','already_completed')
FINISHED=('completed','completed_verified')
REQUEST_CHANGED=-1 # Expiry mark: the approval named another model or prompt.
PUBLIC_CODES=('api_key_missing','daily_limit','request_changed','instructions_private','still_running',*RESTARTABLE)

class NativeBackend:
    def __init__(self,state,api,profile,redact,complete,revision,profiles=None):
        self.state,self.api,self.profile,self.profiles=state,api,profile,profiles
        self.redact=lambda text,current_profile:redact(text,state.masking_profile(current_profile))
        self.complete,self.revision=complete,revision
        self.request=threading.local()
        state.db.executescript('''CREATE TABLE IF NOT EXISTS native_reviews(token_sha TEXT PRIMARY KEY,id INTEGER NOT NULL,actor TEXT NOT NULL,live_revision TEXT NOT NULL,expires REAL NOT NULL,consumed INTEGER NOT NULL DEFAULT 0,receipt_sha TEXT NOT NULL DEFAULT '',result_revision TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS native_saves(token_sha TEXT PRIMARY KEY,id INTEGER NOT NULL,actor TEXT NOT NULL,receipt_sha TEXT NOT NULL,revision TEXT NOT NULL,changes TEXT NOT NULL,expires REAL NOT NULL,consumed INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS native_save_policies(token_sha TEXT PRIMARY KEY,allowed_tags TEXT NOT NULL,non_tag_hash TEXT NOT NULL DEFAULT '',expected_tags TEXT NOT NULL DEFAULT '[]');''')

    @staticmethod
    def token_hash(token):
        if not isinstance(token,str) or len(token)!=43: raise PipelineError('invalid_review_token')
        return hashlib.sha256(token.encode()).hexdigest()

    def identity(self,i,actor):
        if type(i) is not int or i<=0 or not isinstance(actor,str) or not actor.isdecimal() or not 0<int(actor)<2**63:
            raise PipelineError('invalid_native_identity')

    def page(self,i):
        value=getattr(self.request,'page',None)
        if value is None:return self.api.first_page_text(i)
        if isinstance(value,Exception):raise value
        return value

    @contextmanager
    def page_ahead(self,i):
        """Download and parse page 1 before the lock is taken."""
        try:self.request.page=self.api.first_page_text(i)
        except Exception as error:self.request.page=error # Raised where it is needed.
        try:yield
        finally:self.request.page=None

    def needs_page(self,i):
        with self.state.mutex:
            row=self.state.db.execute('SELECT phase,source,profile FROM live_jobs WHERE id=?',(i,)).fetchone()
            if row is None:return True
            return row[0]=='text_review' and (not self.state.has_page_scope(i,row[1]) or row[2]!=self.revision(self.profile) or source_digest(self.state.live.current(i))!=row[1])

    def ingest_new(self,i,actor):
        """Open any document on explicit request, regardless of its ID, age or
        tags. The background poll still never touches the excluded baseline."""
        if self.state.db.execute('SELECT 1 FROM live_jobs WHERE id=?',(i,)).fetchone():return
        existing=self.state.db.execute('SELECT 1 FROM documents WHERE id=?',(i,)).fetchone()
        current=self.state.live.current(i)
        added=dt.datetime.fromisoformat(current['added'].replace('Z','+00:00'))
        if added.tzinfo is None or added>dt.datetime.now(dt.timezone.utc):raise PipelineError('document_not_eligible')
        masked,status=self.redact(self.page(i),self.profile)
        if status!='needs_local_review':raise PipelineError('profile_or_text_not_ready')
        with self.state.db:
            # Preserve every old baseline/dry-run row; the explicit manual
            # exception is recorded separately in the live journal, never polled.
            if not existing:
                self.state.db.execute('INSERT INTO documents(id,status,masked,digest) VALUES (?,?,?,?)',(i,status,masked,hashlib.sha256(masked.encode()).hexdigest()))
            self.state.record_page_scope(current,masked)
            self.state.live.enroll_manual(current,masked,self.revision(self.profile),actor)

    @contextmanager
    def trusted_snapshot(self,i,snapshot):
        # This snapshot is constructed by the permission-checked Paperless backend,
        # not forwarded from browser input. No callback to a blocked web worker.
        if not isinstance(snapshot,dict) or set(snapshot)!={'document','server_time','technical_allowed'} or snapshot['technical_allowed'] is not True:
            raise PipelineError('technical_document_access_missing')
        document=snapshot['document']
        keys={'id','added','modified','content','title','tags','document_type','correspondent','created','owner','permissions'}
        if not isinstance(document,dict) or set(document)!=keys or document['id']!=i or not isinstance(document['content'],str) or len(document['content'])>500000 or not isinstance(document['tags'],list) or any(type(tag) is not int or tag<=0 for tag in document['tags']):
            raise PipelineError('invalid_document_snapshot')
        clock=dt.datetime.fromisoformat(snapshot['server_time'].replace('Z','+00:00'))
        if clock.tzinfo is None or abs((dt.datetime.now(dt.timezone.utc)-clock).total_seconds())>60:raise PipelineError('clock_mismatch')
        class SnapshotAPI:
            base=self.state.live.api.base
            server_time=clock
            def documents(self):return [document]
        with self.state.live.reading(SnapshotAPI()):yield

    def blocked(self,i,row):
        phase=row[1]
        if phase in ('native_save_uncertain','cloud_uncertain'):return 'save_uncertain' if phase=='native_save_uncertain' else phase
        if phase in FINISHED:return 'already_completed'
        if phase in ('native_save_in_flight','cloud_in_flight'):return 'still_running'
        if phase in ('text_review','metadata_review') and (row[3]!=self.revision(self.profile) or source_digest(self.state.live.current(i))!=row[2]):return 'review_outdated'
        # Another model or prompt was chosen: offer a new proposal, never force it.
        if phase=='metadata_review' and self.state.live.request_changed(i):return 'review_outdated'
        return None

    def reopen(self,i,action,new_owner=None):
        # Local only: re-read page 1 and drop the old proposal. The document in
        # Paperless stays untouched and sending needs its own approval again.
        current=self.state.live.current(i)
        masked,status=self.redact(self.page(i),self.profile)
        if status!='needs_local_review' or not masked.strip() or len(masked)>50000:raise PipelineError('profile_or_text_not_ready')
        with self.state.db:
            self.state.db.execute("UPDATE live_jobs SET phase='text_review',source=?,profile=?,text=?,proposal='{}',plan='{}',catalog_hash='',post_hash='',error='' WHERE id=?",(source_digest(current),self.revision(self.profile),masked,i))
            self.state.db.execute('UPDATE documents SET masked=?,digest=? WHERE id=?',(masked,hashlib.sha256(masked.encode()).hexdigest(),i))
            self.state.db.execute('UPDATE native_reviews SET expires=0 WHERE id=?',(i,))
            self.state.db.execute('UPDATE native_saves SET expires=0 WHERE id=?',(i,))
            if new_owner is not None:self.state.db.execute('INSERT OR REPLACE INTO live_native_owners(id,actor) VALUES (?,?)',(i,new_owner))
            self.state.record_page_scope(current,masked)
            self.state.live.event(i,action)

    def restart(self,i,actor,reason):
        """Explicit user decision after checking the document; never automatic."""
        self.identity(i,actor)
        if reason not in RESTARTABLE:raise PipelineError('invalid_restart')
        if not self.state.live.policy.cloud:raise PipelineError('native_cloud_disabled')
        with self.page_ahead(i),self.state.mutex:
            row=self.state.live.row(i)
            # Nobody works on a finished step any more, so any user whom the
            # gateway allows to edit the document may request the next proposal.
            finished=row[1] in FINISHED
            if not finished and self.state.live.native_owner(i)!=actor:raise PipelineError('native_actor_mismatch')
            # The state must still be exactly what the user was shown.
            if self.blocked(i,row)!=reason:raise PipelineError('restart_state_changed')
            self.reopen(i,'restarted_by_user_after_'+row[1],actor if finished else None)
            return {'restarted':True}

    def prepare(self,i,actor):
        self.identity(i,actor)
        if not self.state.live.policy.cloud: raise PipelineError('native_cloud_disabled')
        with self.page_ahead(i) if self.needs_page(i) else nullcontext(),self.state.mutex:
            # Local only; nothing is sent without its own text approval.
            self.ingest_new(i,actor)
            row=self.state.live.row(i)
            if row[1]=='native_save_uncertain':
                self.state.live.reconcile(i,digest(row))
                row=self.state.live.row(i)
            if row[1] in FINISHED:raise PipelineError('already_completed')
            owner=self.state.live.native_owner(i)
            if owner is not None and owner!=actor: raise PipelineError('native_actor_mismatch')
            if owner is None and row[1]!='text_review': raise PipelineError('existing_non_native_workflow')
            reason=self.blocked(i,row)
            if reason=='review_outdated' and row[1]=='text_review':
                # Nothing was sent for this draft, so refreshing it is harmless.
                self.reopen(i,'unsent_review_refreshed');row=self.state.live.row(i);reason=None
            if reason:raise PipelineError(reason)
            self.state.live.check(i,digest(row),self.revision(self.profile),{'text_review','metadata_review'})
            if not self.complete(self.profile): raise PipelineError('profile_or_text_not_ready')
            # Without a key the one-time send would only end as uncertain.
            if row[1]=='text_review' and not self.state.live.client.key_ready():raise PipelineError('api_key_missing')
            if row[1]=='text_review':
                self.state.live.check_limit();self.state.live.model_request(self.spots)
            if row[1]=='text_review':
                scoped=self.state.has_page_scope(i,row[2])
                masked,_=self.redact(row[4] if scoped else self.page(i),self.profile)
                if not scoped or masked!=row[4]:
                    with self.state.db:
                        self.state.db.execute('UPDATE live_jobs SET text=? WHERE id=?',(masked,i))
                        self.state.db.execute('UPDATE documents SET masked=?,digest=? WHERE id=?',(masked,hashlib.sha256(masked.encode()).hexdigest(),i))
                        self.state.record_page_scope(self.state.live.current(i),masked)
                        self.state.db.execute('UPDATE native_reviews SET expires=0 WHERE id=? AND consumed=0',(i,))
                    row=self.state.live.row(i)
            # Legacy drafts may contain all pages. Bound the actual first-page
            # review only after replacing an unscoped draft, never before it.
            if row[1]=='text_review' and (not row[4].strip() or len(row[4])>50000):raise PipelineError('profile_or_text_not_ready')
            token=secrets.token_urlsafe(32)
            cached=row[1]=='metadata_review'
            receipt=secrets.token_urlsafe(32) if cached else ''
            with self.state.db:
                self.state.db.execute('INSERT OR IGNORE INTO live_native_owners(id,actor) VALUES (?,?)',(i,actor))
                self.state.db.execute('INSERT INTO native_reviews(token_sha,id,actor,live_revision,expires,consumed,receipt_sha,result_revision) VALUES (?,?,?,?,?,?,?,?)',(self.token_hash(token),i,actor,digest(row),time.time()+600,int(cached),self.token_hash(receipt) if receipt else '',digest(row) if cached else ''))
                self.state.live.event(i,'native_cached_result_requested' if cached else 'native_review_opened')
            return {'cached':cached,'receipt':receipt,'review_token':token,'text':'' if cached else row[4],'model':MODELS[self.state.settings()['model']]['name'],'expires_in':600,'confirm_hints':self.state.settings()['confirm_hints']}

    def remember(self,i,actor,review_token,text,value):
        self.identity(i,actor)
        if not isinstance(text,str) or not text.strip() or len(text)>50000 or not isinstance(value,str) or not value.strip() or value not in text:
            raise PipelineError('invalid_exclusion_selection')
        with self.state.mutex:
            key=self.token_hash(review_token)
            review=self.state.db.execute('SELECT id,actor,live_revision,expires,consumed FROM native_reviews WHERE token_sha=?',(key,)).fetchone()
            if not review or review[0]!=i or review[1]!=actor or review[3]<time.time() or review[4]:raise PipelineError('review_expired_or_consumed')
            job,_=self.state.live.check(i,review[2],self.revision(self.profile),{'text_review'})
            if not self.state.has_page_scope(i,job[2]) or not redaction_only(text,job[4]):raise PipelineError('first_page_review_required')
            if self.state.live.native_owner(i)!=actor:raise PipelineError('native_actor_mismatch')
            # Rule, current draft and replacement review token commit together.
            # No provider request, metadata change or baseline reset occurs here.
            with self.state.db:
                added=self.state.remember_exclusion(value,actor)
                masked,status=self.redact(text,self.profile)
                if status!='needs_local_review':raise PipelineError('profile_or_text_not_ready')
                self.state.db.execute('UPDATE live_jobs SET text=? WHERE id=?',(masked,i))
                self.state.db.execute('UPDATE documents SET masked=?,digest=? WHERE id=?',(masked,hashlib.sha256(masked.encode()).hexdigest(),i))
                self.state.db.execute('UPDATE native_reviews SET expires=0 WHERE id=? AND consumed=0',(i,))
                token=secrets.token_urlsafe(32)
                self.state.db.execute('INSERT INTO native_reviews(token_sha,id,actor,live_revision,expires) VALUES (?,?,?,?,?)',
                                     (self.token_hash(token),i,actor,digest(self.state.live.row(i)),time.time()+600))
                self.state.record_page_scope(self.state.live.current(i),masked)
                self.state.live.event(i,'local_exclusion_saved')
                count=self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0]
            return {'text':masked,'review_token':token,'expires_in':600,'exclusion_count':count,'added':added}

    def sanitize(self,value):return self.redact(value,self.profile)[0]
    def spots(self,prompt):return self.state.prompt_spots(prompt,self.profile)

    def approve(self,i,actor,token,text):
        self.identity(i,actor)
        if not self.state.live.policy.cloud: raise PipelineError('native_cloud_disabled')
        with self.state.mutex:
            key=self.token_hash(token)
            row=self.state.db.execute('SELECT id,actor,live_revision,expires,consumed FROM native_reviews WHERE token_sha=?',(key,)).fetchone()
            if row and row[:2]==(i,actor) and row[3]==REQUEST_CHANGED and not row[4]:raise PipelineError('request_changed')
            if not row or row[0]!=i or row[1]!=actor or row[3]<time.time() or row[4]: raise PipelineError('review_expired_or_consumed')
            self.state.live.check(i,row[2],self.revision(self.profile),{'text_review'})
            # Before the one-time token is used up.
            self.state.live.check_limit();self.state.live.model_request(self.spots)
            with self.state.db:
                self.state.db.execute('UPDATE native_reviews SET consumed=1 WHERE token_sha=?',(key,))
            request=self.state.live.begin_send(i,row[2],text,self.revision(self.profile),self.complete(self.profile),self.sanitize,native_actor=actor,private=self.spots)
        # Claude may take up to 75 seconds; nobody else has to wait for it.
        self.state.live.transmit(i,text,request)
        with self.state.mutex:
            result=self.state.live.row(i)
            receipt=secrets.token_urlsafe(32)
            with self.state.db:
                self.state.db.execute('UPDATE native_reviews SET receipt_sha=?,result_revision=?,expires=? WHERE token_sha=?',(self.token_hash(receipt),digest(result),time.time()+600,key))
            return {'receipt':receipt}

    def result(self,i,actor,receipt):
        self.identity(i,actor)
        with self.state.mutex:
            row=self.state.db.execute('SELECT id,actor,result_revision,expires FROM native_reviews WHERE receipt_sha=?',(self.token_hash(receipt),)).fetchone()
            if not row or row[0]!=i or row[1]!=actor or row[3]<time.time(): raise PipelineError('receipt_invalid_or_expired')
            job,_=self.state.live.check(i,row[2],self.revision(self.profile),{'metadata_review'})
            if self.state.live.native_owner(i)!=actor: raise PipelineError('native_actor_mismatch')
            return {'proposal':proposal(json.loads(job[5]))}

    def prepare_save(self,i,actor,receipt,changes,workflow_tag_removals=None):
        self.identity(i,actor)
        if not self.state.live.policy.write: raise PipelineError('native_writes_disabled')
        with self.state.mutex:
            self.result(i,actor,receipt)
            job=self.state.live.row(i)
            current=self.state.live.current(i)
            allowed=workflow_tag_removals or []
            if not isinstance(allowed,list) or len(allowed)>100 or any(type(v) is not int or v<=0 for v in allowed):raise PipelineError('invalid_workflow_tag_policy')
            # The inbox tag marks documents for the Bridge and must never vanish.
            allowed=sorted((set(allowed)&set(current['tags']))-{self.state.settings()['inbox_tag']})
            if not isinstance(changes,dict) or set(changes)-{'id','title','tags','document_type','correspondent','created'} or changes.get('id')!=i:
                raise PipelineError('native_save_field_allowlist')
            if 'title' in changes and (not isinstance(changes['title'],str) or not 1<=len(changes['title'])<=128):raise PipelineError('native_title_invalid')
            for field in ('document_type','correspondent'):
                if field in changes and changes[field] is not None and (type(changes[field]) is not int or changes[field]<=0):raise PipelineError('native_object_invalid')
            if 'tags' in changes:
                if not isinstance(changes['tags'],list) or any(type(v) is not int or v<=0 for v in changes['tags']) or not set(current['tags'])<=set(changes['tags']):raise PipelineError('native_tags_not_additive')
            token=secrets.token_urlsafe(32)
            with self.state.db:
                self.state.db.execute('INSERT INTO native_saves(token_sha,id,actor,receipt_sha,revision,changes,expires) VALUES (?,?,?,?,?,?,?)',(self.token_hash(token),i,actor,self.token_hash(receipt),digest(job),json.dumps(changes,sort_keys=True),time.time()+120))
                self.state.db.execute('INSERT INTO native_save_policies(token_sha,allowed_tags) VALUES (?,?)',(self.token_hash(token),json.dumps(allowed)))
                self.state.live.event(i,'native_save_preview_prepared')
            return {'save_token':token,'changes':changes,'workflow_tag_removals':allowed}

    def claim_save(self,i,actor,receipt,token,changes):
        self.identity(i,actor)
        if not self.state.live.policy.write:raise PipelineError('native_writes_disabled')
        with self.state.mutex:
            key=self.token_hash(token)
            row=self.state.db.execute('SELECT id,actor,receipt_sha,revision,changes,expires,consumed FROM native_saves WHERE token_sha=?',(key,)).fetchone()
            if not row or row[0]!=i or row[1]!=actor or row[2]!=self.token_hash(receipt) or row[5]<time.time() or row[6] or json.loads(row[4])!=changes:raise PipelineError('native_save_token_invalid')
            if self.state.live.native_owner(i)!=actor:raise PipelineError('native_actor_mismatch')
            job,current=self.state.live.check(i,row[3],self.revision(self.profile),{'metadata_review'})
            expected=dict(current,**{k:v for k,v in changes.items() if k!='id'})
            with self.state.db:
                self.state.db.execute('UPDATE native_saves SET consumed=1 WHERE token_sha=?',(key,))
                self.state.db.execute('UPDATE native_save_policies SET non_tag_hash=?,expected_tags=? WHERE token_sha=?',
                                     (post_digest(dict(expected,tags=[])),json.dumps(sorted(expected['tags'])),key))
                self.state.db.execute("UPDATE live_jobs SET phase='native_save_in_flight',plan=?,post_hash=?,error='' WHERE id=?",(json.dumps(changes,sort_keys=True),post_digest(expected),i))
                self.state.live.event(i,'native_metadata_approved_and_save_started')
            return {'claimed':True}

    def saved(self,i,actor,token,success):
        self.identity(i,actor)
        if type(success) is not bool:raise PipelineError('invalid_save_outcome')
        with self.state.mutex:
            row=self.state.db.execute('SELECT id,actor,consumed FROM native_saves WHERE token_sha=?',(self.token_hash(token),)).fetchone()
            if not row or row!=(i,actor,1) or self.state.live.native_owner(i)!=actor:raise PipelineError('native_save_token_invalid')
            job=self.state.live.row(i)
            if job[1]!='native_save_in_flight':raise PipelineError('native_save_not_in_flight')
            current=self.state.live.current(i)
            matches=success and post_digest(current)==job[8]
            workflow_tags_changed=False
            policy=self.state.db.execute('SELECT allowed_tags,non_tag_hash,expected_tags FROM native_save_policies WHERE token_sha=?',(self.token_hash(token),)).fetchone()
            if success and not matches and policy and policy[1]:
                expected_tags=set(json.loads(policy[2]));current_tags=set(current['tags'])
                missing=expected_tags-current_tags;inbox=self.state.settings()['inbox_tag']
                workflow_tags_changed=bool(missing and (inbox not in expected_tags or inbox in current_tags) and current_tags<=expected_tags
                    and missing<=set(json.loads(policy[0])) and post_digest(dict(current,tags=[]))==policy[1])
                matches=workflow_tags_changed
            with self.state.db:
                self.state.db.execute('UPDATE live_jobs SET phase=?,error=? WHERE id=?',('completed' if matches else 'native_save_uncertain','' if matches else 'native_save_not_verified',i))
                if matches:self.state.forget_text(i)
                if workflow_tags_changed:self.state.db.execute('UPDATE live_jobs SET post_hash=? WHERE id=?',(post_digest(current),i))
                self.state.live.event(i,'native_save_verified_workflow_tags' if workflow_tags_changed else 'native_save_verified' if matches else 'native_save_uncertain')
            return {'verified':matches,'workflow_tags_changed':workflow_tags_changed}

    def api_key(self,path,body):
        # The gateway admits Paperless administrators only. Neither the key nor
        # an Anthropic error text is ever returned, logged or stored elsewhere.
        fields={'document_id','actor','snapshot'}|({'key'} if path=='/native/api-key-save' else set())
        if not isinstance(body,dict) or set(body)!=fields or body['document_id'] is not None or body['snapshot'] is not None:raise PipelineError('invalid_api_key_request')
        self.identity(1,body['actor'])
        client=self.state.live.client;result='ok'
        if path=='/native/api-key-save':
            if not valid_key(body['key']):result='format'
            else:
                result=client.check_key(body['key'],self.state.settings()['model'])
                if result in ('valid','unchecked'):client.keys.save(body['key'])
        elif path=='/native/api-key-remove':client.keys.remove()
        return {'result':result,**client.keys.status()}

    def administration(self,path,body):
        """Settings menu. The gateway admits Paperless administrators only."""
        area,_,operation=path.removeprefix('/native/').partition('-')
        fields={'settings':{'value'},'profile':{'people','revision'},'rules':{'values','revision'}}[area] if operation=='save' else set()
        if not isinstance(body,dict) or set(body)!={'document_id','actor','snapshot'}|fields or body['document_id'] is not None or body['snapshot'] is not None:raise PipelineError('invalid_administration_request')
        self.identity(1,body['actor'])
        result='ok'
        if operation=='save' and area=='settings':
            refused=self.refuse_request(body['value'])
            if refused:return refused
        with self.state.mutex:
            if operation=='save':
                try:
                    if area=='settings':
                        before=self.state.settings();self.state.save_settings(body['value']);after=self.state.settings()
                        if any(before[key]!=after[key] for key in ('model','instructions')):
                            # An open approval named the former model.
                            with self.state.db:self.state.db.execute('UPDATE native_reviews SET expires=? WHERE consumed=0 AND expires>?',(REQUEST_CHANGED,time.time()))
                    elif area=='profile':self.profiles.save(body['people'],body['revision'])
                    elif not isinstance(body['values'],list):raise PipelineError('invalid_rules')
                    else:self.state.replace_exclusions(body['values'],body['revision'],body['actor'])
                except PipelineError as error:result='changed' if str(error).endswith('_changed_reload') else 'invalid'
            if area=='profile':return {'result':result,**self.profiles.read()}
            if area=='rules':
                values=[r[0] for r in self.state.db.execute('SELECT value FROM privacy_exclusions ORDER BY value')]
                return {'result':result,'revision':self.state.exclusion_revision(),'values':values}
            live=self.state.live
            return {'result':result,'value':self.state.settings(),'models':[{'id':key,'name':model['name']} for key,model in MODELS.items()],
                    'prompt':{'default':DEFAULT_INSTRUCTIONS,'fixed':FIXED_INSTRUCTIONS,'max':MAX_INSTRUCTIONS},'status':{'cloud':live.policy.cloud,'write':live.policy.write,
                    'key':live.client.key_ready(),'profile':bool(self.complete(self.profile)),'calls':live.recent_calls(),
                    'people':len(self.profile.get('people') or []),'rules':self.state.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0]}}

    def refuse_request(self,value):
        # Free lookup without document data, and only for a newly chosen model.
        if not isinstance(value,dict):return None
        own,model=value.get('instructions'),value.get('model')
        if isinstance(own,str) and len(own)<=MAX_INSTRUCTIONS and own.strip():
            # Goes back only to the administrator who has just typed it.
            spots=self.spots(own)
            if spots:return {'result':'private','spots':spots[:5]}
        client=self.state.live.client
        if not isinstance(model,str) or model not in MODELS or model==self.state.settings()['model'] or not client.key_ready():return None
        return {'result':'model'} if client.check_key(client.keys.active()[1].read_text().strip(),model)=='model' else None

    ADMINISTRATION=tuple('/native/'+area+'-'+operation for area in ('settings','profile','rules') for operation in ('read','save'))

    def dispatch(self,path,body):
        if path in self.ADMINISTRATION:return self.administration(path,body)
        if path in ('/native/api-key-status','/native/api-key-save','/native/api-key-remove'):return self.api_key(path,body)
        if path=='/native/write-policy':
            if not isinstance(body,dict) or set(body)!={'document_id','actor','snapshot'} or body['snapshot'] is not None:raise PipelineError('invalid_write_policy')
            self.identity(body['document_id'],body['actor'])
            with self.state.mutex:
                owner=self.state.live.native_owner(body['document_id'])
                row=self.state.live.row(body['document_id']) if owner is not None else None
                # A cancelled text preview has produced no AI proposal. Normal
                # editing remains possible; any changed source invalidates send.
                return {'requires_receipt':bool(owner is not None and row and row[1] not in ('text_review','completed','completed_verified')),'completed_ai_step':bool(owner==body['actor'] and row and row[1] in ('completed','completed_verified'))}
        if not isinstance(body,dict) or 'snapshot' not in body:raise PipelineError('native_snapshot_required')
        i=body.get('document_id')
        with self.trusted_snapshot(i,body['snapshot']):
            return self._dispatch(path,{key:value for key,value in body.items() if key!='snapshot'})

    def _dispatch(self,path,body):
        if not isinstance(body,dict): raise PipelineError('invalid_native_request')
        i,actor=body.get('document_id'),body.get('actor')
        if path=='/native/prepare' and set(body)=={'document_id','actor'}: return self.prepare(i,actor)
        if path=='/native/restart' and set(body)=={'document_id','actor','reason'}: return self.restart(i,actor,body['reason'])
        if path=='/native/approve' and set(body)=={'document_id','actor','review_token','text'}: return self.approve(i,actor,body['review_token'],body['text'])
        if path=='/native/remember' and set(body)=={'document_id','actor','review_token','text','value'}: return self.remember(i,actor,body['review_token'],body['text'],body['value'])
        if path=='/native/result' and set(body)=={'document_id','actor','receipt'}: return self.result(i,actor,body['receipt'])
        if path=='/native/prepare-save' and set(body)=={'document_id','actor','receipt','changes'}:return self.prepare_save(i,actor,body['receipt'],body['changes'])
        if path=='/native/prepare-save' and set(body)=={'document_id','actor','receipt','changes','workflow_tag_removals'}:return self.prepare_save(i,actor,body['receipt'],body['changes'],body['workflow_tag_removals'])
        if path=='/native/claim-save' and set(body)=={'document_id','actor','receipt','save_token','changes'}:return self.claim_save(i,actor,body['receipt'],body['save_token'],body['changes'])
        if path=='/native/saved' and set(body)=={'document_id','actor','save_token','success'}:return self.saved(i,actor,body['save_token'],body['success'])
        raise PipelineError('unsupported_native_request')
