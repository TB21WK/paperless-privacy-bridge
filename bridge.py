"""Paperless Privacy Bridge. Live actions are separately gated and default off."""
import argparse
import base64
import datetime as dt
import email.utils
import fcntl
import hashlib
import hmac
import html
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pipeline import DEFAULT_MODEL, INTERNAL_HOST, MAX_INSTRUCTIONS, MODELS, PreviewPipeline, digest as pipeline_digest, source_digest, PipelineError
from live import Policy as LivePolicy, Workflow as LiveWorkflow
from native_backend import NativeBackend, PUBLIC_CODES
from first_page import extract_first_page, FirstPageError, MAX_PDF

UTC = dt.timezone.utc

def stamp(value):
    result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('timestamp without timezone')
    return result.astimezone(UTC)

class SafeError(PipelineError):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise SafeError('redirect_blocked')

class Paperless:
    def __init__(self):
        self.base = os.getenv('PAPERLESS_URL', 'http://PaperlessNGX:8000').rstrip('/')
        u = urllib.parse.urlsplit(self.base)
        if u.scheme not in ('http', 'https') or u.username or u.password or u.path or u.query or u.fragment:
            raise SafeError('invalid_api_origin')
        self.token = Path('/run/secrets/paperless_api_token').read_text().strip()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.server_time = None

    def first_page_text(self, i):
        if type(i) is not int or i <= 0:
            raise FirstPageError('first_page_unavailable')
        # Paperless serves the searchable archive when present, otherwise the
        # original. Only a real PDF with readable page 1 is accepted locally.
        request = urllib.request.Request(self.base + '/api/documents/' + str(i) + '/download/',
            headers={'Host': INTERNAL_HOST, 'Authorization': 'Token ' + self.token, 'Accept': 'application/json; version=10'})
        try:
            with self.opener.open(request, timeout=30) as response:
                if response.headers.get_content_type() != 'application/pdf':
                    raise FirstPageError('first_page_unavailable')
                raw = response.read(MAX_PDF + 1)
            return extract_first_page(raw)
        except Exception:
            raise FirstPageError('first_page_unavailable') from None

    def get(self, path):
        # Never follow API supplied next URLs, redirects, files, or arbitrary origins.
        if not re.fullmatch(r'/api/(?:documents|tags|document_types|correspondents)/\?(?:[A-Za-z0-9_%=&.\-]+)', path):
            raise SafeError('endpoint_blocked')
        req = urllib.request.Request(self.base + path, headers={'Host': INTERNAL_HOST, 'Authorization': 'Token ' + self.token, 'Accept': 'application/json; version=10'})
        with self.opener.open(req, timeout=30) as response:
            date = response.headers.get('Date')
            if not date:
                raise SafeError('server_time_missing')
            self.server_time = email.utils.parsedate_to_datetime(date).astimezone(UTC)
            raw = response.read(32_000_001)
            if len(raw) > 32_000_000:
                raise SafeError('response_too_large')
            return json.loads(raw)

    def catalogs(self):
        catalogs = {}
        for kind in ('tags','document_types','correspondents'):
            values = []
            expected = None
            for page in range(1,10001):
                data = self.get('/api/'+kind+'/?'+urllib.parse.urlencode({'page':page,'page_size':100,'ordering':'id'}))
                if expected is None: expected=data['count']
                if data['count']!=expected: raise SafeError('catalog_changed')
                values.extend(data['results'])
                if not data.get('next'): break
            else:
                raise SafeError('catalog_limit')
            if len(values)!=expected or len({v['id'] for v in values})!=len(values):
                raise SafeError('catalog_incomplete')
            catalogs[kind]=[{'id':v['id'],'name':v['name']} for v in values]
        return catalogs

    def documents(self):
        docs = {}
        expected = None
        for page in range(1, 100001):
            data = self.get('/api/documents/?' + urllib.parse.urlencode({'page': page, 'page_size': 100, 'ordering': 'id'}))
            count = data['count']
            if expected is None:
                expected = count
            if count != expected:
                raise SafeError('inventory_changed_retry')
            for doc in data['results']:
                if type(doc.get('id')) is not int or doc['id'] in docs:
                    raise SafeError('inventory_invalid')
                docs[doc['id']] = doc
            if not data.get('next'):
                if len(docs) != expected:
                    raise SafeError('inventory_incomplete')
                return list(docs.values())
        raise SafeError('page_limit')

    def new_documents(self, after):
        """Newest first and only above the baseline; without any document text."""
        docs, last, expected = [], None, None
        for page in range(1, 100001):
            data = self.get('/api/documents/?' + urllib.parse.urlencode({'page': page, 'page_size': 100, 'ordering': '-id', 'fields': 'id,added,tags'}))
            if expected is None:
                expected = data['count']
            if data['count'] != expected:
                raise SafeError('inventory_changed_retry')
            for doc in data['results']:
                if type(doc.get('id')) is not int or last is not None and doc['id'] >= last:
                    raise SafeError('inventory_invalid')
                last = doc['id']
                if last <= after:
                    return docs
                docs.append(doc)
            if not data.get('next'):
                return docs
        raise SafeError('page_limit')

    def document(self, i):
        data = self.get('/api/documents/?' + urllib.parse.urlencode({'id__in': i, 'page_size': 2}))
        if len(data['results']) != 1 or data['results'][0].get('id') != i:
            raise SafeError('document_not_visible')
        return data['results'][0]

def valid_instructions(value):
    # None keeps the supplied default, also when a later version improves it.
    return value is None or (isinstance(value, str) and value == normalize(value).strip() and 1 <= len(value) <= MAX_INSTRUCTIONS
                             and all(c == '\n' or c.isprintable() for c in value))


class State:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = (self.directory / 'bridge.lock').open('a')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            self.lock.close()
            raise
        self.db = sqlite3.connect(self.directory / 'state.sqlite3', check_same_thread=False)
        self.mutex = threading.RLock()
        self.retries = {}
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA secure_delete=ON') # Overwrite removed text.
        self.db.executescript('''CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY,status TEXT NOT NULL,masked TEXT NOT NULL DEFAULT '',digest TEXT NOT NULL DEFAULT '',proposal TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS privacy_exclusions(key_sha TEXT PRIMARY KEY,value TEXT NOT NULL,actor TEXT NOT NULL,created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS page_scopes(id INTEGER PRIMARY KEY,source TEXT NOT NULL,masked_digest TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);''')
        self.db.commit()

    def settings(self):
        """Maintained in the menu. The inbox tag of an older baseline stays valid
        until an administrator chooses another one."""
        manifest = json.loads(self.meta().get('manifest', '{}'))
        stored = {k: json.loads(v) for k, v in self.db.execute('SELECT key,value FROM settings')}
        value = {'daily_limit': 50, 'confirm_hints': True, 'inbox_tag': manifest.get('tag_id'), 'model': DEFAULT_MODEL, 'instructions': None, **stored}
        # A model that a later version no longer offers must not block sending.
        return value if value['model'] in MODELS else {**value, 'model': DEFAULT_MODEL}

    def save_settings(self, value):
        tag = value.get('inbox_tag') if isinstance(value, dict) else None
        if (not isinstance(value, dict) or set(value) != {'daily_limit', 'confirm_hints', 'inbox_tag', 'model', 'instructions'}
                or not isinstance(value['model'], str) or value['model'] not in MODELS
                or not valid_instructions(value['instructions'])
                or type(value['daily_limit']) is not int or not 1 <= value['daily_limit'] <= 1000
                or type(value['confirm_hints']) is not bool
                or tag is not None and (type(tag) is not int or not 0 < tag < 2**63)):
            raise SafeError('invalid_settings')
        with self.mutex, self.db:
            self.db.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)', [(k, json.dumps(v)) for k, v in value.items()])

    def record_page_scope(self, doc, text):
        self.db.execute('INSERT OR REPLACE INTO page_scopes VALUES (?,?,?)',
                        (doc['id'],source_digest(doc),hashlib.sha256(text.encode()).hexdigest()))

    def has_page_scope(self, i, source):
        return self.db.execute('SELECT source FROM page_scopes WHERE id=?',(i,)).fetchone() == (source,)

    def visible_page_text(self, i, text):
        row=self.db.execute('SELECT masked_digest FROM page_scopes WHERE id=?',(i,)).fetchone()
        return bool(row and row[0]==hashlib.sha256(text.encode()).hexdigest())

    def masking_profile(self, profile):
        # Extra rules have their own durable store. They never change the
        # personal-profile revision or invalidate already received proposals.
        values=[r[0] for r in self.db.execute('SELECT value FROM privacy_exclusions ORDER BY key_sha')]
        return dict(profile,additional_values=list(profile.get('additional_values',[]))+values)

    def prompt_spots(self, text, profile):
        return prompt_spots(text, self.masking_profile(profile))

    def exclusion_revision(self):
        rows=self.db.execute('SELECT key_sha,value FROM privacy_exclusions ORDER BY key_sha').fetchall()
        return hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()

    def remember_exclusion(self, value, actor):
        value=exclusion_value(value)
        key=hashlib.sha256(value.casefold().encode()).hexdigest()
        exists=self.db.execute('SELECT value FROM privacy_exclusions WHERE key_sha=?',(key,)).fetchone()
        # Unicode casefold expands e.g. ß -> ss, while regex IGNORECASE does
        # not. Keep such separately marked spellings as real additional rules.
        if exists and re.fullmatch(re.escape(exists[0]),value,flags=re.I) is None:
            key=hashlib.sha256(('literal-variant:'+value.lower()).encode()).hexdigest()
            exists=self.db.execute('SELECT value FROM privacy_exclusions WHERE key_sha=?',(key,)).fetchone()
        if not exists and self.db.execute('SELECT count(*) FROM privacy_exclusions').fetchone()[0]>=200:
            raise SafeError('exclusion_limit')
        self.db.execute('INSERT OR IGNORE INTO privacy_exclusions VALUES (?,?,?,?)',
                        (key,value,actor,dt.datetime.now(UTC).isoformat()))
        return not bool(exists)

    def replace_exclusions(self, values, revision, actor):
        values = [exclusion_value(v) for v in values if not isinstance(v, str) or v.strip()]
        if len(values) > 200:
            raise SafeError('exclusion_limit')
        with self.mutex, self.db:
            if revision != self.exclusion_revision():
                raise SafeError('exclusions_changed_reload')
            self.db.execute('DELETE FROM privacy_exclusions')
            for value in values:
                self.remember_exclusion(value, actor)

    def meta(self):
        return dict(self.db.execute('SELECT key,value FROM meta'))

    def baseline(self, api, tag_id=None):
        if self.meta():
            raise SafeError('baseline_already_exists')
        first = api.documents()
        second = api.documents()
        ids = sorted(d['id'] for d in first)
        if ids != sorted(d['id'] for d in second):
            raise SafeError('inventory_changed_retry')
        now = dt.datetime.now(UTC)
        if not api.server_time or abs((now - api.server_time).total_seconds()) > 60:
            raise SafeError('clock_mismatch')
        cutoff = max(now, api.server_time) + dt.timedelta(minutes=2)
        manifest = {'schema': 1, 'cutoff': cutoff.isoformat(), 'ids': ids, 'max_id': max(ids, default=0), 'tag_id': tag_id, 'origin': api.base}
        encoded = json.dumps(manifest, sort_keys=True)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        # DB is the authoritative atomic snapshot. No partially initialized metadata.
        with self.db:
            self.db.executemany('INSERT INTO documents(id,status) VALUES (?,?)', [(i, 'excluded_baseline') for i in ids])
            self.db.executemany('INSERT INTO meta VALUES (?,?)', [('manifest', encoded), ('sha256', digest)])
        self.export_manifest()
        return len(ids), cutoff.isoformat(), digest

    def export_manifest(self):
        meta = self.meta()
        if not meta:
            raise SafeError('baseline_required')
        manifest = meta['manifest']
        if hashlib.sha256(manifest.encode()).hexdigest() != meta['sha256']:
            raise SafeError('baseline_integrity_failed')
        temp = self.directory / 'baseline.json.tmp'
        temp.write_text(json.dumps({'snapshot': json.loads(manifest), 'sha256': meta['sha256']}, indent=2))
        os.replace(temp, self.directory / 'baseline.json')
        return json.loads(manifest)

    def poll(self, api, profile):
        # Network access never holds the lock: ordinary saving in Paperless
        # asks this process for permission and would have to wait for it.
        with self.mutex:
            baseline = self.export_manifest()
            known = {r[0] for r in self.db.execute('SELECT id FROM documents WHERE id>?', (baseline['max_id'],))}
            inbox = self.settings()['inbox_tag']
        if baseline['origin'] != api.base:
            raise SafeError('paperless_origin_changed')
        if inbox is None:
            return # No automatic preparation; every document can still be opened by hand.
        docs = api.new_documents(baseline['max_id'])
        server_time = api.server_time
        if not server_time or abs((dt.datetime.now(UTC) - server_time).total_seconds()) > 60:
            raise SafeError('clock_mismatch')
        for doc in docs:
            i = doc['id']
            if i in known:
                continue
            try:
                added = stamp(doc['added'])
                eligible = i > baseline['max_id'] and added > stamp(baseline['cutoff'])
                if eligible and added > server_time:
                    # HTTP Date has second precision; retry rather than lose a fresh scan.
                    continue
            except (KeyError, ValueError, TypeError):
                eligible = False
            if not eligible:
                with self.mutex, self.db:
                    self.db.execute('INSERT OR IGNORE INTO documents(id,status) VALUES (?,?)', (i, 'excluded_old_or_uncertain'))
                continue
            # Missing tag may be a delayed workflow; leave unseen and check later.
            if inbox not in doc.get('tags', []):
                continue
            attempts, due = self.retries.get(i, (0, 0))
            if time.monotonic() < due:
                continue
            try:
                # Document first: a later change then invalidates this text.
                current = api.document(i)
                first_page = api.first_page_text(i)
            except Exception:
                # Missing searchable PDF: retry locally, never whole OCR. The
                # second attempt follows at once, later ones up to hourly.
                self.retries[i] = (attempts + 1, time.monotonic() + (min(3600, 60 * 2 ** min(attempts, 6)) if attempts else 0))
                continue
            self.retries.pop(i, None)
            if inbox not in current.get('tags', []):
                continue
            with self.mutex:
                # A user may have opened the same document in the meantime.
                if self.db.execute('SELECT 1 FROM documents WHERE id=?', (i,)).fetchone():
                    continue
                masked, status = redact(first_page, self.masking_profile(profile))
                with self.db:
                    self.db.execute('INSERT INTO documents(id,status,masked,digest) VALUES (?,?,?,?)', (i, status, masked, hashlib.sha256(masked.encode()).hexdigest()))
                    self.record_page_scope(current,masked)
                    if status == 'needs_local_review' and hasattr(self,'preview'):
                        self.preview.enroll(current,masked,profile_revision(profile))
                    if status == 'needs_local_review' and hasattr(self,'live'):
                        self.live.enroll(current,masked,profile_revision(profile))

    # Masked text may still contain leftovers, so it is not kept longer than needed.
    TEXTS = (('live_jobs','text'),('documents','masked'),('pipeline_jobs','text'))

    def tables(self):
        return {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def forget_text(self, i):
        """Part of the transaction that completes a document."""
        names = self.tables()
        for table, column in self.TEXTS:
            if table in names:
                self.db.execute(f"UPDATE {table} SET {column}='' WHERE id=?", (i,))

    def purge(self):
        """Remove texts of finished steps and long expired tokens. The journal
        (live_events), phases, hashes and accepted proposals stay untouched."""
        with self.mutex:
            names = self.tables()
            cleared = 0
            with self.db:
                if 'live_jobs' in names:
                    for table, column in self.TEXTS:
                        if table in names:
                            cleared += self.db.execute(f"UPDATE {table} SET {column}='' WHERE {column}<>'' AND id IN (SELECT id FROM live_jobs WHERE phase IN ('completed','completed_verified'))").rowcount
                if 'pipeline_jobs' in names:
                    cleared += self.db.execute("UPDATE pipeline_jobs SET text='' WHERE text<>'' AND phase='simulated_done'").rowcount
                if 'native_reviews' in names:
                    limit = (time.time() - 86400,)
                    self.db.execute('DELETE FROM native_reviews WHERE expires<?', limit)
                    self.db.execute('DELETE FROM native_saves WHERE expires<?', limit)
                    self.db.execute('DELETE FROM native_save_policies WHERE token_sha NOT IN (SELECT token_sha FROM native_saves)')
            if cleared:
                try:
                    # Also drop copies left in free pages by earlier versions.
                    self.db.execute('VACUUM')
                except sqlite3.Error:
                    pass # Too little temporary space must never stop the Bridge.
            return cleared


def normalize(text):
    return unicodedata.normalize('NFKC', text).replace('\u00ad', '')


# Order matters: a labelled or complete form comes before its shorter parts.
# Every pattern must leave its own result unchanged, because sending requires
# that masking the approved text again changes nothing.
STREET_NUMBER = r'[ \t]*\d{1,4}(?:[ \t]?[A-Za-z])?(?:[ \t]*[-/][ \t]*\d{1,4}(?:[ \t]?[A-Za-z])?)?(?!\w|[.,]\d)'
PATTERNS = [re.compile(pattern) for pattern in (
    r'(?<![\w.+\-])[\w.+\-]+\s*@\s*[\w.\-]+\.[A-Za-z]{2,}',
    r'\b[A-Z]{2}\s*\d{2}(?:\s*[A-Z0-9]){11,30}\b',
    # Numbers without monetary/date punctuation; never span OCR lines.
    r'(?<!\w)\+\d{1,3}[ ()\d-]{6,}\d(?!\w)',
    r'(?i)\b(?:Tel(?:efon)?|Fon|Phone|Mobil(?:e)?)\.?[ \t]*[:.]?[ \t]*[+(]?\d[ ()\d/-]{5,}\d',
    # Unlabelled German number: area code, then at least five more digits.
    r'(?<![\w.,/-])\(?0[1-9]\d{1,4}\)?[ \t]*(?:[/-][ \t]*)?\d(?:[ \t/-]?\d){4,12}(?!\w|[.,]\d)',
    r'(?i)\b(?:IBAN|Konto(?:nummer)?|Steuer[- ]?ID|Versicherungsnummer|Kundennummer|Mitgliedsnummer|Geburtsdatum)\s*[:#]?\s*[^\n]+',
    r'(?i)(?<![^\W_])(?:Kunden|Vertrags(?:konto)?|Versicherungs(?:schein)?|Policen|Mitglieds|Patienten|Personal|Steuer|Konto|Depot|Zähler|Identifikations|Id)[- ]?(?:Nummer|Nr|ID)\.?[ \t]*[:#]?[ \t]*(?=[\w/.-]*\d)\w[\w/.-]*(?:[ \t]\d{2,4}(?![\w.,/-]))*',
    r'(?i)(?<!\w)(?:geb(?:oren)?\.?(?:[ \t]+am)?|Geburtstag)[ \t:]*\d{1,2}\.[ \t]?(?:\d{1,2}\.|[a-zä]{3,9}\.?)[ \t]?\d{2,4}(?!\d)',
    r'(?<![\w.,])\d{7,}(?![\w.,])',
    r'(?i)(?<!\w)[X*•]{4,}[ -]*(?:\d[ -]*){1,4}(?!\w)',
    r'(?i)\b(?:Membership|Member|Customer|Insurance|Account|Policy)[ \t]*(?:No\.?|Number|ID|#)[^\n:;]{0,40}:[ \t]*[A-Z0-9][A-Z0-9/-]{3,}',
    # Unlabelled long mixed identifiers remain sensitive even with OCR letters.
    r'(?i)(?<!\w)(?=[A-Z0-9]{12,}(?!\w))(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]{12,}(?!\w)',
    # "Am Alten Markt 5", "Unter den Linden 12": only where an address line or
    # part ends, so that "Im Januar 2024" and running text stay readable.
    r'(?m)(?:^|(?<=[,;]))[ \t]*(?:Am|An de[rmn]|Auf de[rmn]|Beim|Hinter de[rmn]|Im|In de[rmn]|Unter de[rmn]|Vor de[rmn]|Zum|Zur)[ \t]+'
    r'(?!(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember|Montag|Dienstag|Mittwoch|Donnerstag|Freitag|Samstag|Sonntag|Monat|Jahr|Quartal|Zeitraum|Rechnung|Seite|Punkt|Abschnitt|Kapitel|Artikel|Anlage)\b)'
    r'[A-ZÄÖÜ][\wäöüß.-]*(?:[ \t]+[A-ZÄÖÜ][\wäöüß.-]*)?[ \t]+\d{1,3}(?:[ \t]?[a-zA-Z])?(?=[ \t]*(?:$|[,;]|(?:D-)?\d{5}\b))',
    r'(?<!\w)(?:[A-ZÄÖÜ][\wäöüß.-]*[ \t]+){1,2}(?i:Straße|Strasse|Str\.?|Weg|Platz|Gasse|Allee|Ring|Damm|Ufer|Markt|Hof|Steig|Chaussee|Promenade)'+STREET_NUMBER,
    r'(?i)(?<![\wäöüß.-])[\wäöüß.-]+(?:straße|strasse|str\.?|weg|platz|gasse|allee)[ \t]*\d+[a-z]?(?:[ \t]*[-/][ \t]*\d+[a-z]?)?',
    # Postcode and town; five-digit amounts with a unit stay readable.
    r'(?<![\w.,-])(?:D-)?(?!00)\d{5}[ \t]+(?!(?i:Euro?|USD|CHF|kWh|MWh|km|Kilometer|Meter|Liter|Stück|Stk|Punkte|Tage|Stunden|Personen|Cent|Seiten|Watt|Gramm|Datum|Seite)\b)'
    r'(?:(?:Bad|Sankt|St\.)[ \t]+)?[A-ZÄÖÜ][^\W\d_]+(?:-[^\W\d_]+)*(?:[ \t]+(?:am|an der|im|in der|ob der)[ \t]+[A-ZÄÖÜ][^\W\d_]+)?',
)]


LABELLED = next(p for p in PATTERNS if p.pattern.startswith(r'(?i)\b(?:IBAN|'))


def profile_patterns(value):
    """Longer values match anywhere, also inside words joined by OCR. Short
    names would damage ordinary words ("Ute" in "Minute") and need a boundary:
    a non-letter, a genitive s, or the capital letters of joined words."""
    value = normalize(value).strip()
    literal = r'\s*'.join(re.escape(p) for p in value.split())
    if len(value) > 4 or not value.isalpha():
        return [re.compile(literal, re.I)]
    letter = r'[^\W\d_]'
    return [re.compile(rf"(?<!{letter}){literal}(?:['’]?s)?(?!{letter})", re.I),
            re.compile(rf'(?:(?<!{letter})|(?<=[a-zäöüß])){re.escape(value.capitalize())}(?:(?!{letter})|(?=[A-ZÄÖÜ]))')]


def prompt_spots(text, profile):
    """What an own prompt must not contain. It is typed, not scanned: a label
    without a number ("Kundennummer: weglassen") is an instruction, and a name
    counts as a word of its own, not inside another one ("Klaus" in "Klausel")."""
    text, spots, letter = normalize(text), [], r'[^\W\d_]'
    for value in profile.get('additional_values', []):
        spots += rule_pattern(value).findall(text)
    for pattern in PATTERNS:
        spots += [m[0] for m in pattern.finditer(text) if pattern is not LABELLED or sum(c.isdigit() for c in m[0]) >= 4]
    for person in profile.get('people', []):
        for value in person.get('values', []):
            if not isinstance(value, str) or not value.strip():
                continue
            literal = r'\s*'.join(re.escape(p) for p in normalize(value).split())
            spots += re.findall(rf"(?<!{letter}){literal}(?:['’]?s)?(?!{letter})", text, re.I)
    return list(dict.fromkeys(spot.strip() for spot in spots))


def rule_pattern(value):
    value=exclusion_value(value)
    pattern=r'\s*'.join(re.escape(p) for p in value.split())
    if value[0].isalnum():pattern=r'(?<!\w)'+pattern
    if value[-1].isalnum():pattern+=r'(?!\w)'
    return re.compile(pattern,re.I)


def mask_once(text, profile):
    # Apply remembered literal phrases first: heuristic masking must not split
    # a remembered full phrase and leave one of its private words behind.
    for value in sorted(profile.get('additional_values',[]),key=len,reverse=True):
        text=rule_pattern(value).sub('[PRIVATE]',text)
    for pattern in PATTERNS:
        text = pattern.sub('[PRIVATE]', text)
    for person in profile.get('people', []):
        for value in sorted(person.get('values', []), key=len, reverse=True):
            if isinstance(value, str) and value.strip():
                for pattern in profile_patterns(value):
                    text = pattern.sub('[PRIVATE]', text)
    return text


def redact(text, profile):
    if not isinstance(text, str) or not text.strip() or len(text) > 500000:
        return '', 'blocked_empty_or_large'
    text = normalize(text)
    # A masked name can uncover a number that OCR had joined to it. Repeat until
    # nothing changes: sending refuses text that masking would still alter.
    for _ in range(10):
        before, text = text, mask_once(text, profile)
        if text == before:
            break
    # Heuristics cannot certify absence of personal data. Every result stays blocked for cloud.
    return text, 'needs_local_review' if profile_complete(profile) else 'blocked_profile_incomplete'


def profile_complete(profile):
    required = {'names', 'addresses_current_previous', 'email_phone', 'iban_account', 'birthdate', 'tax_id', 'insurance_customer_ids'}
    people = profile.get('people', [])
    try:
        profile_people(profile)
    except SafeError:
        return False
    return bool(people) and all(p.get('reviewed_categories') == sorted(required) and p.get('values') for p in people)


def exclusion_value(value):
    if not isinstance(value,str) or len(value)>1000:raise SafeError('invalid_exclusion')
    value=' '.join(normalize(value).split())
    if not 2<=len(value)<=500 or any(ord(c)<32 for c in value) or '[private]' in value.casefold():
        raise SafeError('invalid_exclusion')
    try:value.encode('utf-8')
    except UnicodeError:raise SafeError('invalid_exclusion') from None
    return value


CATEGORIES = {
    'names': 'Namen und Schreibvarianten',
    'addresses_current_previous': 'Aktuelle und frühere Adressen',
    'email_phone': 'Eigene E-Mail-Adressen und Telefonnummern',
    'iban_account': 'IBAN und Kontonummern',
    'birthdate': 'Geburtsdatum (verschiedene Schreibweisen)',
    'tax_id': 'Steuer-ID',
    'insurance_customer_ids': 'Versicherungs- und Kundennummern',
}
# Offered only while the profile names nobody; otherwise it defines the people.
DEFAULT_PEOPLE = ('person-1', 'person-2', 'person-3')


def profile_people(profile):
    people = profile.get('people') or []
    # The settings form accepts 100 fields: 15 for each person.
    if not isinstance(people, list) or len(people) > 6 or not all(isinstance(p, dict) for p in people):
        raise SafeError('invalid_profile_people')
    ids = tuple(p.get('id') for p in people)
    if len(set(map(str, ids))) != len(ids) or any(not isinstance(i, str) or not re.fullmatch(r'[a-z0-9-]{1,40}', i) for i in ids):
        raise SafeError('invalid_profile_people')
    return ids or DEFAULT_PEOPLE


def profile_revision(profile):
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


def build_profile(people):
    """The only way to a stored profile, for the menu and the local page."""
    def clean(values):
        if not isinstance(values, list) or len(values) > 400 or not all(isinstance(v, str) for v in values) or sum(map(len, values)) > 12000:
            raise SafeError('invalid_profile_field')
        items = [normalize(v.strip()) for v in values if v.strip()]
        if len(items) > 100 or any(len(v) < 2 or len(v) > 500 or any(ord(c) < 32 for c in v) for v in items):
            raise SafeError('invalid_profile_value')
        return list(dict.fromkeys(items))
    if not isinstance(people, list) or not people:
        raise SafeError('invalid_profile_people')
    result = {'people': []}
    for person in people:
        if not isinstance(person, dict) or set(person) != {'id', 'groups', 'legacy_values', 'reviewed_categories'}:
            raise SafeError('invalid_profile_field')
        groups, reviewed = person['groups'], person['reviewed_categories']
        if not isinstance(groups, dict) or set(groups) != set(CATEGORIES):
            raise SafeError('invalid_profile_field')
        if not isinstance(reviewed, list) or not all(isinstance(c, str) and c in CATEGORIES for c in reviewed):
            raise SafeError('invalid_review')
        groups = {category: clean(groups[category]) for category in CATEGORIES}
        legacy = clean(person['legacy_values'])
        values = list(dict.fromkeys(legacy + [v for group in groups.values() for v in group]))
        result['people'].append({'id': person['id'], 'groups': groups, 'legacy_values': legacy, 'values': values, 'reviewed_categories': sorted(set(reviewed))})
    profile_people(result) # Number and form of the ids.
    if len(json.dumps(result).encode()) > 250000:
        raise SafeError('profile_too_large')
    return result


def profile_form(profile):
    """The editable view; profiles of older versions only have plain values."""
    people = {p['id']: p for p in profile.get('people') or []}
    result = []
    for person in profile_people(profile):
        data = people.get(person, {})
        groups = data.get('groups') or {}
        result.append({'id': person, 'groups': {c: groups.get(c, []) for c in CATEGORIES},
                       'legacy_values': data.get('legacy_values', data.get('values', []) if not groups else []),
                       'reviewed_categories': [c for c in data.get('reviewed_categories', []) if c in CATEGORIES]})
    return result


def settings_profile(fields, people=DEFAULT_PEOPLE):
    def lines(key):
        value = fields.get(key, [''])
        if len(value) != 1:
            raise SafeError('invalid_profile_field')
        return value[0].splitlines()
    def checked(key):
        value = fields.get(key, [])
        if value not in ([], ['yes']):
            raise SafeError('invalid_review')
        return bool(value)
    return build_profile([{'id': person, 'groups': {c: lines(person + '_' + c) for c in CATEGORIES},
                           'legacy_values': lines(person + '_legacy'),
                           'reviewed_categories': [c for c in CATEGORIES if checked(person + '_reviewed_' + c)]} for person in people])


def save_profile(directory, profile):
    # Write a new private inode and replace atomically; never write through a symlink.
    directory = Path(directory)
    fd, name = tempfile.mkstemp(prefix='.privacy-', dir=directory)
    try:
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(profile, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, directory / 'privacy.json')
        dirfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def load_profile():
    override = Path(os.getenv('STATE_DIR', '/state')) / 'privacy.json'
    if override.is_symlink():
        raise SafeError('profile_symlink_blocked')
    source = override if override.exists() else Path(os.getenv('PROFILE_FILE', '/config/privacy.json'))
    return json.loads(source.read_text())


def validate_proposal(value):
    if not isinstance(value, dict) or set(value) != {'title', 'tags', 'document_type', 'correspondent', 'created'}:
        raise SafeError('proposal_fields')
    if not isinstance(value['title'], str) or not 1 <= len(value['title']) <= 128:
        raise SafeError('proposal_title')
    if not isinstance(value['tags'], list) or len(value['tags']) > 30 or any(type(i) is not int or i <= 0 for i in value['tags']):
        raise SafeError('proposal_tags')
    for field in ('document_type', 'correspondent'):
        if value[field] is not None and (type(value[field]) is not int or value[field] <= 0):
            raise SafeError('proposal_id')
    if value['created'] is not None:
        dt.date.fromisoformat(value['created'])
    return json.dumps(value, ensure_ascii=False)


class ProfileStore:
    """Shares the running profile object, so a change applies at once."""
    def __init__(self, state, profile):
        self.state, self.profile = state, profile

    def read(self):
        with self.state.mutex:
            return {'revision': profile_revision(self.profile), 'people': profile_form(self.profile),
                    'categories': CATEGORIES, 'complete': profile_complete(self.profile)}

    def replace(self, updated, revision):
        with self.state.mutex:
            if revision != profile_revision(self.profile):
                raise SafeError('profile_changed_reload')
            save_profile(self.state.directory, updated)
            self.profile.clear()
            self.profile.update(updated)

    def save(self, people, revision):
        self.replace(build_profile(people), revision)


def serve(state, api, profile):
    password = Path('/run/secrets/ui_password').read_text().strip()
    if len(password) < 24:
        raise SafeError('ui_password_too_short')
    credential = 'Basic ' + base64.b64encode(('review:' + password).encode()).decode()
    csrf = secrets.token_urlsafe(32)
    state.preview = PreviewPipeline(state)
    state.live = LiveWorkflow(state,api,LivePolicy.environment())
    state.native = NativeBackend(state,api,profile,redact,profile_complete,profile_revision,ProfileStore(state,profile))
    native_enabled = os.getenv('NATIVE_ADAPTER_ENABLED','false') == 'true'
    native_key = Path('/run/secrets/native_bridge_token').read_text().strip() if native_enabled else ''
    if native_enabled and len(native_key)<32:
        raise SafeError('native_pairing_missing')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def reply(self, code, body, authenticate=False):
            raw = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            if authenticate:
                self.send_header('WWW-Authenticate', 'Basic realm="Privacy Bridge"')
            self.end_headers()
            self.wfile.write(raw)
        def authorized(self):
            if not hmac.compare_digest(self.headers.get('Authorization', ''), credential):
                self.reply(401, 'Anmeldung erforderlich', True)
                return False
            return True
        def settings_page(self):
            with state.mutex:
                current = json.loads(json.dumps(profile))
            people = {p['id']: p for p in current.get('people', [])}
            body = '<!doctype html><html lang="de"><meta charset="utf-8"><title>Datenschutz-Einstellungen</title><nav><a href="/">Dokumente</a></nav><h1>Datenschutz-Einstellungen</h1>'
            body += '<p>Diese Angaben bleiben auf deinem NAS. Die Eingabe verändert keine Betriebsfreigaben. Eine Angabe pro Zeile, Telefonnummern auch in unterschiedlichen Schreibweisen eintragen.</p><p>Speichern gilt sofort für neue, noch nicht erfasste Dokumente. Bereits erfasste Dokumente werden nicht erneut verarbeitet. Unbekannte Nummern werden weiterhin vorsorglich maskiert.</p>'
            body += '<p><a href="/exclusions">Zusätzliche lokal gespeicherte Maskierungsregeln verwalten</a></p>'
            body += '<form method="post" action="/settings" autocomplete="off">'
            body += f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="revision" value="{profile_revision(current)}">'
            for person in profile_people(current):
                data = people.get(person, {})
                groups = data.get('groups', {})
                legacy = data.get('legacy_values', data.get('values', []) if not groups else [])
                body += f'<fieldset><legend>{person.capitalize()}</legend>'
                body += f'<p><label>Bisherige zusätzliche Maskierungswerte<br><textarea name="{person}_legacy" rows="3" cols="60" spellcheck="false">{html.escape(chr(10).join(legacy))}</textarea></label></p>'
                for category, label in CATEGORIES.items():
                    value = html.escape(chr(10).join(groups.get(category, [])))
                    checked = ' checked' if category in data.get('reviewed_categories', []) else ''
                    body += f'<p><label>{label}<br><textarea name="{person}_{category}" rows="3" cols="60" spellcheck="false">{value}</textarea></label><br><label><input type="checkbox" name="{person}_reviewed_{category}" value="yes"{checked}>Kategorie vollständig geprüft (oder nicht zutreffend)</label></p>'
                body += '</fieldset>'
            body += '<p><button>Datenschutzprofil lokal speichern</button></p></form></html>'
            self.reply(200, body)

        def exclusions_page(self):
            with state.mutex:
                values=[r[0] for r in state.db.execute('SELECT value FROM privacy_exclusions ORDER BY value')]
                revision=state.exclusion_revision()
            body='<!doctype html><html lang="de"><meta charset="utf-8"><title>Zusätzliche Maskierungsregeln</title><a href="/settings">Datenschutz-Einstellungen</a><h1>Zusätzliche Maskierungsregeln</h1>'
            body+='<p>Diese Angaben bleiben im lokalen Zustand auf dem NAS. Sie werden vor jeder künftigen Übertragung maskiert. Bereits gesendete Dokumente werden nicht erneut verarbeitet. Eine Regel pro Zeile, höchstens 200 Regeln. Absenderfirmen nur maskieren, wenn sie nicht mehr als Korrespondent erkennbar sein sollen.</p>'
            body+='<form method="post" action="/exclusions" autocomplete="off">'
            body+=f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="revision" value="{revision}">'
            body+=f'<label>Zusätzliche Maskierungswerte<br><textarea name="values" rows="12" cols="70" spellcheck="false">{html.escape(chr(10).join(values))}</textarea></label>'
            body+='<p><button>Maskierungsregeln lokal speichern</button></p></form></html>'
            self.reply(200,body)

        def pipeline_page(self):
            with state.mutex:
                rows=state.db.execute('SELECT id,phase,source,profile,text,proposal,plan FROM pipeline_jobs ORDER BY id DESC LIMIT 100').fetchall()
            body='<!doctype html><html lang="de"><meta charset="utf-8"><title>Zwei Freigaben testen</title><a href="/">Dokumente</a><h1>Zwei Freigaben · Lokale Simulation</h1><p>Kein Claude-Aufruf und keine Änderung an Paperless. Der Testvorschlag wird lokal erzeugt und ist kein KI-Ergebnis. Nur neue Scans nach Einrichtung dieser Stufe erscheinen hier. Bisherige Freigaben gelten hier nicht.</p>'
            for row in rows:
                i,phase,source,prof,text,value,plan=row
                body+=f'<hr><h2>Dokument {i}</h2>'
                if phase=='simulated_done':
                    body+='<p>Beide Freigaben lokal getestet. Keine Übertragung erfolgt.</p>'
                    continue
                if not text:
                    body+='<p>Vorgang abgeschlossen; der Text wurde gelöscht.</p>'
                    continue
                if phase=='await_text_review' and not state.visible_page_text(i,text):
                    body+='<p>Alte Textvorschau gesperrt. Bitte das Dokument in Paperless öffnen; dort wird ausschließlich Seite 1 neu lokal geprüft.</p>'
                    continue
                action='/simulate-text' if phase=='await_text_review' else '/simulate-metadata'
                body+=f'<form method="post" action="{action}"><input type="hidden" name="id" value="{i}"><input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="revision" value="{pipeline_digest(row)}">'
                if phase=='await_text_review':
                    body+=f'<p>Schritt 1: Bereinigten Text vollständig prüfen und verbleibende persönliche Angaben entfernen.</p><textarea name="text" rows="18" cols="80" spellcheck="false">{html.escape(text)}</textarea><p><label><input type="checkbox" name="checked" value="yes" required>Text vollständig lokal geprüft</label></p><button>Textfreigabe nur simulieren</button>'
                else:
                    body+='<p>Schritt 2: Lokalen Testvorschlag prüfen. Objektbezeichnungen müssen in Paperless bereits existieren. Leere Felder lassen vorhandene Werte unverändert.</p>'
                    value=json.loads(value)
                    labels={'title':'Titel','tags':'Zusätzliche Schlagwörter (ein Name pro Zeile)','document_type':'Dokumenttyp','correspondent':'Korrespondent','created':'Dokumentdatum (JJJJ-MM-TT)'}
                    for field,label in labels.items():
                        content='\n'.join(value[field]) if field=='tags' else value[field] or ''
                        body+=f'<p><label>{label}<br><textarea name="{field}" rows="2" cols="65">{html.escape(content)}</textarea></label></p>'
                    body+='<p><label><input type="checkbox" name="checked" value="yes" required>Metadaten vollständig lokal geprüft</label></p><button>Übernahme nur simulieren</button>'
                body+='</form>'
            self.reply(200,body+'</html>')

        def live_page(self):
            labels={'text_review':'Text prüfen','cloud_in_flight':'Claude-Anfrage läuft','cloud_uncertain':'Claude-Ausgang unklar – keine Wiederholung','metadata_review':'Vorschlag bearbeiten','patch_review':'Änderungen vor Übernahme prüfen','patch_in_flight':'Übernahme läuft','patch_uncertain':'Übernahme unklar – nur lesend prüfen','completed':'Übernahme bestätigt','completed_verified':'Übernahme durch Nachprüfung bestätigt'}
            with state.mutex:
                rows=state.db.execute('SELECT '+state.live.COLUMNS+' FROM live_jobs ORDER BY id DESC LIMIT 100').fetchall()
                meta=dict(state.db.execute('SELECT key,value FROM live_meta'))
            cloud=state.live.policy.cloud
            write=state.live.policy.write
            body='<!doctype html><html lang="de"><meta charset="utf-8"><title>Claude-Vorschläge</title><a href="/">Dokumente</a><h1>Claude-Vorschläge und Übernahme</h1>'
            body+=f'<p>Textübertragung: {"freigeschaltet, nur nach Einzelfreigabe" if cloud else "gesperrt"}. Paperless-Übernahme: {"freigeschaltet, nur nach zweiter Freigabe" if write else "gesperrt"}.</p>'
            body+='<p>Nur neue Scans nach gesonderter Betriebsaktivierung können hier erscheinen. Bisherige Dokumente und Testfreigaben werden nicht übernommen. Kein automatischer Versand. Pro Dokument entstehen beim Senden API-Kosten.</p>'
            if meta: body+='<p>Aufnahmegrenze (UTC): '+html.escape(meta['cutoff'])+'</p>'
            for row in rows:
                i,phase,source,prof,text,value,plan,catalog_hash,post_hash,error=row
                body+=f'<hr><h2 id="doc{i}">Dokument {i}</h2><p>{html.escape(labels.get(phase,phase))}</p>'
                if state.live.native_owner(i) is not None:
                    body+='<p>Dieser Vorschlag wird direkt in Paperless geprüft und dort nach der zweiten Bestätigung gespeichert.</p>'
                    continue
                if error: body+='<p>Technischer Status: '+html.escape(error)+'</p>'
                if phase in ('completed','completed_verified','cloud_in_flight','patch_in_flight','cloud_uncertain'): continue
                if phase=='text_review' and not state.visible_page_text(i,text):
                    body+='<p>Alte Textvorschau gesperrt. Bitte Seite 1 in Paperless erneut zur lokalen Prüfung öffnen.</p>'
                    continue
                action={'text_review':'/live-send','metadata_review':'/live-plan','patch_review':'/live-apply','patch_uncertain':'/live-reconcile'}[phase]
                body+=f'<form method="post" action="{action}"><input type="hidden" name="id" value="{i}"><input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="revision" value="{pipeline_digest(row)}">'
                if phase=='text_review':
                    disabled='' if cloud else ' disabled'
                    body+=f'<p>Nur diesen bereinigten Text an Claude senden. Verbleibende persönliche Angaben vor der Freigabe entfernen.</p><textarea name="text" rows="18" cols="80" spellcheck="false">{html.escape(text)}</textarea><p><label><input type="checkbox" name="checked" value="yes" required>Text vollständig geprüft; ich gebe genau diesen Text für den kostenpflichtigen Claude-Aufruf frei.</label></p><button{disabled}>Geprüften Text an Claude senden</button>'
                elif phase=='metadata_review':
                    value=json.loads(value)
                    names={'title':'Titel','tags':'Zusätzliche Schlagwörter (ein vorhandener Name pro Zeile)','document_type':'Dokumenttyp','correspondent':'Korrespondent','created':'Datum (JJJJ-MM-TT)'}
                    body+='<p>Claude-Vorschlag prüfen und bearbeiten. Es werden nur bereits vorhandene Schlagwörter, Typen und Korrespondenten verwendet. Noch keine Änderung an Paperless.</p>'
                    for field,label in names.items():
                        content='\n'.join(value[field]) if field=='tags' else value[field] or ''
                        body+=f'<p><label>{label}<br><textarea name="{field}" rows="2" cols="65">{html.escape(content)}</textarea></label></p>'
                    body+='<button>Änderungen zur Prüfung anzeigen</button>'
                elif phase=='patch_review':
                    value=json.loads(value)
                    names={'title':'Titel','tags':'Zusätzliche Schlagwörter','document_type':'Dokumenttyp','correspondent':'Korrespondent','created':'Datum'}
                    body+='<p>Diese Änderungen werden übernommen. Vorhandene Schlagwörter bleiben erhalten; leere optionale Werte bleiben unverändert. Bitte während der Übernahme dasselbe Dokument nicht parallel bearbeiten.</p><dl>'
                    for field,label in names.items():
                        content=', '.join(value[field]) if field=='tags' else value[field]
                        body+='<dt>'+label+'</dt><dd>'+html.escape(content or '(unverändert)')+'</dd>'
                    disabled='' if write else ' disabled'
                    body+=f'</dl><p><label><input type="checkbox" name="checked" value="yes" required>Ich habe die Änderungen geprüft und gebe genau diese Übernahme nach Paperless frei.</label></p><button{disabled}>Geprüfte Änderungen übernehmen</button> <button formaction="/live-edit" formnovalidate>Vorschlag bearbeiten</button>'
                else:
                    body+='<p>Nur den aktuellen Paperless-Stand mit dem bereits freigegebenen Plan vergleichen. Es wird nichts erneut geschrieben.</p><button>Ergebnis nur lesend prüfen</button>'
                body+='</form>'
            self.reply(200,body+'</html>')

        def do_GET(self):
            if not self.authorized():
                return
            if self.path == '/live':
                return self.live_page()
            if self.path == '/pipeline':
                return self.pipeline_page()
            if self.path == '/settings':
                return self.settings_page()
            if self.path == '/exclusions':
                return self.exclusions_page()
            if self.path != '/':
                return self.reply(404, 'Nicht gefunden')
            with state.mutex:
                rows = state.db.execute("SELECT id,status,masked,proposal FROM documents WHERE status NOT LIKE 'excluded%' ORDER BY id DESC LIMIT 100").fetchall()
                counts = state.db.execute('SELECT status,count(*) FROM documents GROUP BY status').fetchall()
            body = '<!doctype html><html lang="de"><meta charset="utf-8"><title>Privacy Bridge</title><h1>Privacy Bridge · Dry-Run</h1><p>Maskierte Vorschau; auch diese kann Restdaten enthalten. Keine automatische Datenschutzfreigabe. Betriebsfreigaben sind auf der Seite Claude-Vorschläge und Übernahme sichtbar.</p>'
            if state.live.policy.cloud:
                body=body.replace('Privacy Bridge · Dry-Run','Privacy Bridge · Freigabebetrieb')
            body += '<nav><a href="/settings">Datenschutz-Einstellungen</a> · <a href="/pipeline">Zwei Freigaben testen</a> · <a href="/live">Claude-Vorschläge und Übernahme</a></nav>'
            body += '<pre>' + html.escape(json.dumps(counts)) + '</pre>'
            for i, status, masked, proposal in rows:
                if not masked and not state.visible_page_text(i,masked):
                    body+=f'<hr><h2>Dokument {i}</h2><p>Vorgang abgeschlossen; der Text wurde gelöscht.</p>'
                    continue
                if not state.visible_page_text(i,masked):
                    body+=f'<hr><h2>Dokument {i}</h2><p>Frühere Textvorschau gesperrt; ausschließlich Seite 1 in Paperless neu lokal prüfen.</p>'
                    continue
                sample = proposal if proposal != '{}' else json.dumps({'title':'Lokal prüfen', 'tags':[], 'document_type':None, 'correspondent':None, 'created':None})
                body += f'<hr><h2>Dokument {i}</h2><p>{html.escape(status)}</p><pre>{html.escape(masked)}</pre>'
                if status != 'approved_dry_run':
                    body += f'<form method="post" action="/approve"><input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="id" value="{i}"><p>Metadatenvorschlag (lokal manuell, IDs aus Paperless):</p><textarea name="proposal" rows="8" cols="80">{html.escape(sample)}</textarea><p><label><input type="checkbox" required name="checked" value="yes">Vorschau und Metadaten lokal geprüft</label></p><button>Nur lokal freigeben – keine Übertragung</button></form>'
            self.reply(200, body + '</html>')
        def native_request(self):
            status=503
            value={'error':'native_step_unavailable_or_uncertain'}
            try:
                if not native_enabled:
                    status,value=423,{'error':'native_adapter_disabled'}
                elif not hmac.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+native_key).encode()):
                    status,value=403,{'error':'native_auth_required'}
                elif self.headers.get_content_type()!='application/json':
                    status,value=400,{'error':'json_required'}
                else:
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=3000000:raise SafeError('request_size')
                    value=state.native.dispatch(self.path,json.loads(self.rfile.read(size)))
                    status=200
            except FirstPageError:
                status,value=423,{'error':'first_page_unavailable'}
            except PipelineError as error:
                if str(error) in PUBLIC_CODES:status,value=423,{'error':str(error)}
            except Exception:
                pass
            raw=json.dumps(value,ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(raw)))
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers();self.wfile.write(raw)

        def do_POST(self):
            if self.path.startswith('/native/'):
                return self.native_request()
            if not self.authorized():
                return
            try:
                if self.path not in ('/approve', '/settings', '/exclusions', '/simulate-text', '/simulate-metadata', '/live-send', '/live-plan', '/live-apply', '/live-reconcile', '/live-edit') or self.headers.get('Content-Type') != 'application/x-www-form-urlencoded':
                    raise SafeError('invalid_request')
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= (250000 if self.path in ('/settings','/exclusions','/simulate-text','/live-send') else 16384):
                    raise SafeError('request_size')
                fields = urllib.parse.parse_qs(self.rfile.read(size).decode(), strict_parsing=True, keep_blank_values=True, max_num_fields=100)
                if len(fields.get('csrf', [])) != 1 or not hmac.compare_digest(fields['csrf'][0], csrf):
                    raise SafeError('csrf_required')
                if self.path=='/exclusions':
                    if set(fields)!={'csrf','revision','values'} or len(fields['values'])!=1:
                        raise SafeError('invalid_exclusion_form')
                    if len(fields['revision'])!=1:raise SafeError('invalid_exclusion_form')
                    state.replace_exclusions(fields['values'][0].splitlines(),fields['revision'][0],'local-admin')
                    return self.reply(200,'<p>Maskierungsregeln lokal gespeichert. Es wurde nichts an Claude gesendet.</p><a href="/exclusions">Zurück zu den Regeln</a>')
                if self.path == '/settings':
                    updated = settings_profile(fields, profile_people(profile))
                    if len(fields.get('revision', [])) != 1:
                        raise SafeError('profile_changed_reload')
                    ProfileStore(state, profile).replace(updated, fields['revision'][0])
                    return self.reply(200, '<p>Datenschutzprofil auf dem NAS gespeichert. Gilt ab sofort für neue Dokumente. Betriebsfreigaben bleiben unverändert.</p><a href="/settings">Zurück zu den Einstellungen</a> · <a href="/">Dokumente</a>')
                if self.path not in ('/live-plan','/live-reconcile','/live-edit') and fields.get('checked') != ['yes']:
                    raise SafeError('review_required')
                if self.path.startswith('/live-'):
                    i=int(fields['id'][0])
                    revision=fields['revision'][0]
                    if self.path=='/live-send':
                        with state.mutex:
                            checked=(profile_revision(profile),profile_complete(profile))
                        # The Claude request itself must not hold the lock.
                        state.live.send(i,revision,fields['text'][0],*checked,lambda text:redact(text,state.masking_profile(profile))[0])
                    else:
                        with state.mutex:
                            if self.path=='/live-plan':
                                value={'title':fields['title'][0],'tags':[v.strip() for v in fields['tags'][0].splitlines() if v.strip()],'document_type':fields['document_type'][0].strip() or None,'correspondent':fields['correspondent'][0].strip() or None,'created':fields['created'][0].strip() or None}
                                state.live.prepare_plan(i,revision,value,profile_revision(profile))
                            elif self.path=='/live-edit':
                                state.live.edit_plan(i,revision,profile_revision(profile))
                            elif self.path=='/live-apply':
                                state.live.apply(i,revision,profile_revision(profile))
                            else:
                                state.live.reconcile(i,revision)
                    return self.reply(200,'<p>Schritt abgeschlossen. Den aktuellen Status bitte auf der Dokumentseite prüfen.</p><a href="/live">Weiter</a>')
                if self.path in ('/simulate-text','/simulate-metadata'):
                    i=int(fields['id'][0])
                    with state.mutex:
                        current=next((d for d in api.documents() if d['id']==i),None)
                        if current is None: raise SafeError('document_not_visible')
                        revision=fields['revision'][0]
                        if self.path=='/simulate-text':
                            state.preview.simulate_claude(i,revision,fields['text'][0],current,profile_revision(profile),profile_complete(profile))
                        else:
                            value={'title':fields['title'][0],'tags':[v.strip() for v in fields['tags'][0].splitlines() if v.strip()], 'document_type':fields['document_type'][0].strip() or None,'correspondent':fields['correspondent'][0].strip() or None,'created':fields['created'][0].strip() or None}
                            state.preview.simulate_patch(i,revision,value,current,profile_revision(profile),api.catalogs())
                    return self.reply(200,'<p>Freigabe lokal simuliert. Keine Übertragung und keine Änderung an Paperless.</p><a href="/pipeline">Weiter</a>')
                proposal = validate_proposal(json.loads(fields['proposal'][0]))
                with state.mutex, state.db:
                    changed = state.db.execute("UPDATE documents SET proposal=?,status='approved_dry_run' WHERE id=? AND status IN ('needs_local_review','blocked_profile_incomplete')", (proposal, int(fields['id'][0]))).rowcount
                    if changed != 1:
                        raise SafeError('document_not_reviewable')
                self.reply(200, '<p>Freigabe lokal gespeichert. Kein PATCH, keine Cloud.</p><a href="/">Zurück</a>')
            except Exception:
                if self.path.startswith('/live-'):
                    self.reply(400,'<p>Schritt angehalten. Bitte den aktuellen Dokumentstatus prüfen. Bei unklarem Ausgang wird nichts automatisch wiederholt.</p><a href="/live">Status prüfen</a>')
                else:
                    self.reply(400, 'Anfrage abgelehnt. Keine externe Änderung.')
    def worker():
        while True:
            try:
                state.poll(api, profile)
                print('poll_ok', flush=True)
            except Exception:
                print('poll_failed_closed', flush=True)
            try:
                state.purge()
            except Exception:
                print('purge_failed_closed', flush=True)
            time.sleep(60)
    threading.Thread(target=worker, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', 8080), Handler).serve_forever()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['baseline', 'serve', 'status'])
    args = parser.parse_args()
    try:
        LivePolicy.environment()  # Invalid flags or missing activation fail before startup.
        state = State(os.getenv('STATE_DIR', '/state'))
        if args.command == 'status':
            b = state.export_manifest()
            print(json.dumps({'baseline_count':len(b['ids']), 'max_id':b['max_id'], 'cutoff':b['cutoff'], 'sha256':state.meta()['sha256']}))
        elif args.command == 'baseline':
            count, cutoff, digest = state.baseline(Paperless())
            print(json.dumps({'baseline_count':count, 'cutoff':cutoff, 'sha256':digest}))
        else:
            state.export_manifest()  # Never silently initialize a new baseline.
            serve(state, Paperless(), load_profile())
    except Exception:
        print('operation_failed_closed; check configuration, permissions, API, clock and baseline; no secret/content output', flush=True)
        raise SystemExit(1)

if __name__ == '__main__':
    main()
