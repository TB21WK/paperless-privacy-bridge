"""Paperless runtime 3.4.2 native UI extension; never calls any cloud provider itself."""
import json
import os
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
from django.http import HttpResponse,JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.request import clone_request
from documents.models import Document,Tag,Correspondent,DocumentType
from documents.permissions import has_perms_owner_aware,permitted_object_ids
from paperless.config import AIConfig
from django.db import transaction
from django.utils import timezone
from django.contrib.auth.models import User

class ReviewPermission(BasePermission):
    def has_permission(self,request,view):
        return bool(request.user and request.user.is_authenticated and request.user.is_active and request.user.has_perm('documents.change_document'))

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): raise RuntimeError('bridge_redirect_blocked')


def _call(operation,i,user,*,snapshot,**extra):
    if os.getenv('PAPERLESS_PRIVACY_BRIDGE_ENABLED','false')!='true': raise RuntimeError('native_extension_disabled')
    origin=os.getenv('PAPERLESS_PRIVACY_BRIDGE_URL','http://paperless-privacy-bridge:8080')
    if origin!='http://paperless-privacy-bridge:8080': raise RuntimeError('bridge_origin_not_approved')
    token=Path('/run/secrets/privacy_bridge_token').read_text().strip()
    if len(token)<32: raise RuntimeError('bridge_pairing_missing')
    body={'document_id':int(i),'actor':str(user.pk),'snapshot':snapshot,**extra}
    request=urllib.request.Request(origin+'/native/'+operation,data=json.dumps(body,ensure_ascii=False).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},method='POST')
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with opener.open(request,timeout=90) as response:
        raw=response.read(2000001)
        if len(raw)>2000000: raise RuntimeError('bridge_response_large')
        return json.loads(raw)


def _document(request,pk):
    doc=get_object_or_404(Document.objects.select_related('owner','root_document__owner'),pk=pk)
    if not request.user.is_authenticated or not request.user.is_active or not request.user.has_perm('documents.change_document') or not has_perms_owner_aware(request.user,'change_document',doc):
        return None
    return doc


def _snapshot(view,doc):
    from documents.serialisers import DocumentSerializer
    keys=('id','added','modified','content','title','tags','document_type','correspondent','created','owner','permissions')
    # Same serializer/effective OCR as the REST API, without rendering filenames,
    # notes, custom fields or RAG material into the outbound cloud request.
    doc=Document.objects.select_related('owner','root_document__owner').prefetch_related('versions').get(pk=doc.pk)
    # Paperless automatically expands permission fields for PATCH/PUT. Always
    # serialize the same read representation used during text review so a save
    # is not falsely rejected as a changed source. Authentication is retained.
    read_request=clone_request(view.request,'GET')
    data=DocumentSerializer(doc,context={'request':read_request,'view':view},fields=list(keys)).data
    technical=User.objects.filter(username='paperless-ai',is_active=True).first()
    allowed=bool(technical and technical.has_perm('documents.view_document') and technical.has_perm('documents.change_document') and has_perms_owner_aware(technical,'view_document',doc) and has_perms_owner_aware(technical,'change_document',doc))
    return {'document':{key:data.get(key) for key in keys},'server_time':timezone.now().isoformat(),'technical_allowed':allowed}


def review(view,request,pk):
    if not AIConfig().ai_enabled:return Response({'privacy':['KI ist ausgeschaltet.']},status=423)
    doc=_document(request,pk)
    if doc is None: return Response({'privacy':['Keine Bearbeitungsberechtigung.']},status=403)
    try:
        if request.method=='GET':
            value=_call('prepare',pk,request.user,snapshot=_snapshot(view,doc))
            value['csrf_token']=get_token(request._request)
            return Response(value,headers={'Cache-Control':'no-store'})
        body=request.data
        if not isinstance(body,dict) or set(body)!={'review_token','text'} or not isinstance(body['text'],str) or not 0<len(body['text'])<=50000:
            return Response({'privacy':['Ungültige Textfreigabe.']},status=400)
        return Response(_call('approve',pk,request.user,snapshot=_snapshot(view,doc),review_token=body['review_token'],text=body['text']),headers={'Cache-Control':'no-store'})
    except Exception:
        # Never log exception text, request bodies, headers or provider responses.
        return Response({'privacy':['Datenschutzfreigabe nicht verfügbar oder Ausgang unklar. Keine automatische Wiederholung. Die Bridge kann noch gesperrt sein, das Dokument ausgeschlossen oder der Prüfstand verändert sein.']},status=503)


def _resolve(names,model,perm,user):
    objects=list(model.objects.filter(pk__in=permitted_object_ids(user,model,perm)))
    selected=[];unmatched=[]
    for name in names:
        matches=[obj for obj in objects if obj.name.casefold()==name.casefold()]
        if len(matches)==1:
            if matches[0].pk not in selected:selected.append(matches[0].pk)
        elif name not in unmatched:unmatched.append(name)
    return selected,unmatched


def suggestions(view,request,pk):
    if not AIConfig().ai_enabled:return Response({'privacy':['KI ist ausgeschaltet.']},status=423)
    doc=_document(request,pk)
    if doc is None:return Response({'privacy':['Keine Bearbeitungsberechtigung.']},status=403)
    failure=request.headers.get('X-Privacy-Flow-Failure','')
    stage,separator,code=failure.partition(':')
    allowed={400,401,403,409,423,428,429,500,502,503,504}
    if separator and stage in ('prepare','approve','cancel','browser') and code.isdecimal() and int(code) in allowed:
        status=int(code)
        message='Textprüfung abgebrochen. Es wurde kein Text gesendet.' if stage=='cancel' else ('Die Textfreigabe konnte nicht abgeschlossen werden. Bitte den Ausgang prüfen und nicht erneut senden, solange er unklar ist.' if stage=='approve' else 'Die lokale Textprüfung ist nicht verfügbar. Es wurde keine neue KI-Anfrage gestartet.')
        # An older XHR client can report a failed review through this read-only
        # response. This branch never retrieves a proposal or invokes a model.
        return Response({'privacy':[message],'privacy_stage':stage},status=status,headers={'Cache-Control':'no-store'})
    receipt=request.headers.get('X-Privacy-Receipt','')
    if len(receipt)!=43:return Response({'privacy':['Vor dem KI-Vorschlag muss der bereinigte Text bestätigt werden.']},status=428)
    try:
        value=_call('result',pk,request.user,snapshot=_snapshot(view,doc),receipt=receipt)['proposal']
        if set(value)!={'title','tags','document_type','correspondent','created'}: raise ValueError('proposal_schema')
        if not isinstance(value['title'],str) or len(value['title'])>128: raise ValueError('proposal_title')
        tags,unmatched_tags=_resolve(value['tags'],Tag,'view_tag',request.user)
        types,unmatched_types=_resolve([value['document_type']] if value['document_type'] else [],DocumentType,'view_documenttype',request.user)
        correspondents,unmatched_correspondents=_resolve([value['correspondent']] if value['correspondent'] else [],Correspondent,'view_correspondent',request.user)
        return Response({'title':value['title'],'tags':tags,'suggested_tags':unmatched_tags,'document_types':types,'suggested_document_types':unmatched_types,'correspondents':correspondents,'suggested_correspondents':unmatched_correspondents,'storage_paths':[],'suggested_storage_paths':[],'dates':[value['created']] if value['created'] else []},headers={'Cache-Control':'no-store'})
    except Exception:
        return Response({'privacy':['Kein gültiger freigegebener Vorschlag vorhanden. Es wurde keine neue KI-Anfrage gestartet.']},status=409)


def native_script(request):
    return HttpResponse((Path(__file__).parent/'privacy_bridge_assets/native.js').read_bytes(),content_type='text/javascript',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})


def native_style(request):
    return HttpResponse((Path(__file__).parent/'privacy_bridge_assets/native.css').read_bytes(),content_type='text/css',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})


def save_review(view,request,pk):
    doc=_document(request,pk)
    if doc is None:return Response({'privacy':['Keine Bearbeitungsberechtigung.']},status=403)
    try:
        data=request.data
        if not isinstance(data,dict) or set(data)!={'receipt','changes'} or len(data['receipt'])!=43:raise ValueError('save_request')
        changes=data['changes']
        if isinstance(changes,dict):
            changes=dict(changes)
            # The native client always adds this editor preference, even when
            # untouched. AI review preserves all existing tags unconditionally.
            if 'remove_inbox_tags' in changes:
                if type(changes.pop('remove_inbox_tags')) is not bool:raise ValueError('inbox_preference')
        allowed={'id','title','created','tags','document_type','correspondent'}
        if not isinstance(changes,dict) or set(changes)-allowed or changes.get('id')!=doc.pk:raise ValueError('save_fields')
        # Validate without calling serializer.save().
        serializer=view.get_serializer(doc,data=changes,partial=True)
        serializer.is_valid(raise_exception=True)
        changes=dict(changes)
        display=[]
        if 'title' in changes:display.append({'label':'Titel','value':str(changes['title'])})
        if 'created' in changes:display.append({'label':'Dokumentdatum','value':str(changes['created'])})
        for field,model,perm,label in [('tags',Tag,'view_tag','Schlagwörter'),('document_type',DocumentType,'view_documenttype','Dokumenttyp'),('correspondent',Correspondent,'view_correspondent','Korrespondent')]:
            if field not in changes:continue
            ids=changes[field] if field=='tags' else ([] if changes[field] is None else [changes[field]])
            if not isinstance(ids,list) or any(type(i) is not int or i<=0 for i in ids):raise ValueError('ids')
            existing=set(doc.tags.values_list('id',flat=True)) if field=='tags' else set()
            visible=model.objects.filter(pk__in=permitted_object_ids(request.user,model,perm))
            names={obj.pk:obj.name for obj in visible.filter(pk__in=ids)}
            if set(ids)-set(names)-existing:raise ValueError('object_visibility')
            if field=='tags':
                changes[field]=sorted(set(ids)|existing)
                visible_names={obj.pk:obj.name for obj in visible.filter(pk__in=changes[field])}
                rendered=', '.join(visible_names.get(i,'Vorhandenes Schlagwort') for i in changes[field])
            else:rendered=names.get(changes[field],'(leer)')
            display.append({'label':label,'value':rendered or '(leer)'})
        value=_call('prepare-save',pk,request.user,snapshot=_snapshot(view,doc),receipt=data['receipt'],changes=changes)
        value['preview']=display
        return Response(value,headers={'Cache-Control':'no-store'})
    except Exception:
        return Response({'privacy':['Speicherfreigabe nicht verfügbar. Die Schreibfunktion kann gesperrt sein oder das Dokument wurde inzwischen geändert. KI-Änderungen dürfen nur Titel, Datum, Tags, Typ und Korrespondent betreffen.']},status=409)


def guarded_update(view,request,original):
    failure=request.headers.get('X-Privacy-Flow-Failure','')
    stage,separator,code=failure.partition(':')
    if separator and stage in ('save-prepare','save-cancel','browser') and code.isdecimal() and int(code) in {400,401,403,409,423,428,429,500,502,503,504}:
        if _document(request,view.kwargs['pk']) is None:return Response({'privacy':['Keine Bearbeitungsberechtigung.']},status=403)
        message='Speichern abgebrochen. Die Änderungen wurden nicht übernommen.' if stage=='save-cancel' else 'Die Speicherfreigabe ist nicht verfügbar. Es wurde keine Übernahme gestartet.'
        return Response({'privacy':[message],'privacy_stage':stage},status=int(code),headers={'Cache-Control':'no-store'})
    receipt=request.headers.get('X-Privacy-Receipt','')
    if not receipt:
        # Browser memory may be lost on reload. The durable Bridge journal, not
        # a client header, decides whether an AI proposal still needs approval.
        try:
            policy=_call('write-policy',view.kwargs['pk'],request.user,snapshot=None)
            if policy.get('requires_receipt') is not False:
                return Response({'privacy':['Ein KI-Vorschlag wartet auf Freigabe. Bitte erneut Vorschlagen öffnen und anschließend die Speicherbestätigung verwenden.']},status=428)
        except Exception:
            return Response({'privacy':['Die lokale Freigabeprüfung ist nicht erreichbar. Es wurde nichts gespeichert.']},status=503)
        return original()
    token=request.headers.get('X-Privacy-Save','')
    if len(receipt)!=43 or len(token)!=43:return Response({'privacy':['Speichern benötigt die zweite ausdrückliche Bestätigung.']},status=428)
    claimed=False
    i=None
    try:
        with transaction.atomic():
            i=int(view.kwargs['pk'])
            locked=get_object_or_404(Document.objects.select_for_update(),pk=i)
            if not request.user.has_perm('documents.change_document') or not has_perms_owner_aware(request.user,'change_document',locked):
                return Response({'privacy':['Keine Bearbeitungsberechtigung.']},status=403)
            changes=dict(request.data)
            _call('claim-save',i,request.user,snapshot=_snapshot(view,locked),receipt=receipt,save_token=token,changes=changes)
            claimed=True
            # Tags are added, not replaced: no removal of concurrent/additional tags.
            tags=changes.get('tags')
            if tags is not None:
                request.data.pop('tags',None)
                locked.tags.add(*tags)
            response=original()
            if not 200<=response.status_code<300:raise RuntimeError('save_not_successful')
    except Exception:
        if claimed:
            try:_call('saved',i,request.user,snapshot=_snapshot(view,Document.objects.get(pk=i)),save_token=token,success=False)
            except Exception:pass
        return Response({'privacy':['Übernahme angehalten oder Ausgang unklar. Keine automatische Wiederholung. Bitte Dokumentstand prüfen.']},status=409)
    try:
        outcome=_call('saved',i,request.user,snapshot=_snapshot(view,Document.objects.get(pk=i)),save_token=token,success=True)
        response['X-Privacy-Save-Status']='verified' if outcome.get('verified') else 'unconfirmed'
    except Exception:response['X-Privacy-Save-Status']='unconfirmed'
    return response
