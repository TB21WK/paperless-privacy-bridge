/* Paperless runtime 3.4.2: keep proposals in the native editor; review text first. */
(() => {
  'use strict';
  if (window.__privacyBridgeNativeInstalled) return;
  window.__privacyBridgeNativeInstalled = true;
  const originalFetch = window.fetch.bind(window);
  const xhrOpen = XMLHttpRequest.prototype.open;
  const xhrSend = XMLHttpRequest.prototype.send;
  const xhrHeader = XMLHttpRequest.prototype.setRequestHeader;
  const records = new WeakMap();
  const receipts = new Map();
  const correspondentHints = new Map();
  const xhrAbort = XMLHttpRequest.prototype.abort;
  let gesture = {at: 0, document: null};
  let activeReview = null;
  const currentDocument = () => (location.pathname.match(/\/documents\/(\d+)(?:\/|$)/) || [])[1] || null;
  const aiDocument = (url, method) => {
    try {
      const parsed = new URL(url, location.href);
      if (parsed.origin !== location.origin || String(method).toUpperCase() !== 'GET') return null;
      return (parsed.pathname.match(/^\/api\/documents\/(\d+)\/ai_suggestions\/$/) || [])[1] || null;
    } catch (_) { return null; }
  };
  document.addEventListener('click', (event) => {
    const button = event.target instanceof Element ? event.target.closest('button') : null;
    if (event.isTrusted && button && button.closest('pngx-suggestions-dropdown')) {
      gesture = {at: performance.now(), document: currentDocument()};
    }
  }, true);
  const deliberate = (id) => gesture.document === id && performance.now() - gesture.at < 2500;
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  };
  // Only known short codes from the local adapter select a hint. Server texts
  // are never displayed, so nothing unexpected can reach the page.
  const causes = {
    first_page: 'Seite 1 enthält keinen sicher lesbaren Text. Bitte eine durchsuchbare PDF-Fassung hinterlegen.',
    technical_access: 'Der technische Nutzer der Privacy Bridge darf dieses Dokument nicht sehen oder bearbeiten. Bitte ihn im Dokument unter „Berechtigungen“ bei Anzeigen und Bearbeiten eintragen und das Dokument speichern.',
    api_key_missing: 'Es ist kein Anthropic-Schlüssel hinterlegt. Ein Administrator kann ihn in Paperless unter „Privacy Bridge“ eintragen.',
    daily_limit: 'Die eingestellte Höchstzahl an Claude-Anfragen in 24 Stunden ist erreicht. Ein Administrator kann sie in Paperless unter „Privacy Bridge“ ändern.',
    request_changed: 'Modell oder Prompt wurden inzwischen in den Einstellungen geändert. Bitte schließen und „Vorschlagen“ erneut wählen.',
    instructions_private: 'Der eigene Prompt enthält private Angaben. Ein Administrator kann ihn in Paperless unter „Privacy Bridge“ ändern.',
    still_running: 'Für dieses Dokument läuft noch ein Vorgang. Bitte kurz warten und erneut versuchen.',
    changed: 'Das Dokument wurde inzwischen geändert. Bitte neu laden und erneut prüfen.',
    csrf: 'Die Browserfreigabe ist abgelaufen. Bitte die Seite neu laden.',
    change_permission: 'Dir fehlt das Recht, dieses Dokument zu bearbeiten.',
    object_permission: 'Dir fehlt das Recht, dieses Dokument zu bearbeiten.',
    paperless_permission: 'Dokument nicht verfügbar oder keine ausreichende Berechtigung. Eventuell bitte neu anmelden.',
    privacy_administrator: 'Dauerhafte Regeln dürfen nur Paperless-Administratoren anlegen.'
  };
  // Blocked steps that only the user may reopen after checking the document.
  const restarts = {
    save_uncertain: ['Letzte Übernahme nicht bestätigt', 'Beim letzten Speichern konnte nicht bestätigt werden, ob alle KI-Vorschläge übernommen wurden. Bitte zuerst Titel, Datum, Tags, Dokumenttyp und Korrespondent im Dokument prüfen.', 'Stand geprüft, neu beginnen'],
    cloud_uncertain: ['Letzte Anfrage nicht bestätigt', 'Der Ausgang der letzten Anfrage an Claude ist unklar. Sie wurde möglicherweise schon berechnet.', 'Neu beginnen'],
    review_outdated: ['Vorschlag veraltet', 'Das Dokument, das Datenschutzprofil, das Modell oder der Prompt wurde geändert, seit Claude den Vorschlag erstellt hat. Er wird deshalb nicht mehr angeboten.', 'Neu beginnen'],
    already_completed: ['Neuen Vorschlag anfordern?', 'Für dieses Dokument wurde bereits ein KI-Vorschlag übernommen.', 'Neuen Vorschlag anfordern',
      'Die übernommenen Angaben bleiben im Dokument, bis du neue speicherst. Ein neuer Vorschlag kostet erneut und wird erst gesendet, wenn du den Text freigibst.']
  };
  class PrivacyStepError extends Error {
    constructor(stage,status,code) {
      const allowed = new Set([400,401,403,409,423,428,429,500,502,503,504]);
      status = allowed.has(status) ? status : 503;
      const cause = Object.hasOwn(causes,code) ? causes[code] : '';
      const message = stage === 'remember'
        ? 'Die Maskierungsregel konnte nicht sicher bestätigt werden. Bitte Textprüfung erneut öffnen. Es wurde nichts an Claude gesendet.'
        : stage === 'save-cancel'
        ? 'Speichern abgebrochen. Die Änderungen wurden nicht übernommen.'
        : stage === 'save-write'
        ? `Die KI-Speicherung wurde nicht bestätigt (HTTP ${status}). Zusätzliche manuelle Änderungen wurden nicht gestartet. Bitte Dokumentstand prüfen.`
        : stage === 'manual-save'
        ? 'Der KI-Schritt ist abgeschlossen. Die zusätzlichen manuellen Änderungen konnten nicht bestätigt werden. Bitte Dokumentstand prüfen; keine automatische Wiederholung.'
        : stage === 'save-prepare'
        ? `Die Speicherfreigabe konnte nicht vorbereitet werden (HTTP ${status}). Es wurde keine Übernahme gestartet.`
        : stage === 'cancel'
        ? 'Textprüfung abgebrochen. Es wurde kein Text gesendet.'
        : stage === 'approve'
        ? `Die Textfreigabe konnte nicht abgeschlossen werden (HTTP ${status}). Bitte den Ausgang prüfen und nicht erneut senden, solange er unklar ist.`
        : `Die lokale Textprüfung ist nicht verfügbar (HTTP ${status}). Es wurde keine neue KI-Anfrage gestartet.`;
      super(cause && stage !== 'approve' ? `${message} ${cause}` : message);
      this.stage=stage;this.status=status;this.code=code;
    }
  }
  const stepError = error => error instanceof PrivacyStepError ? error : new PrivacyStepError('browser',503);
  const failureResponse = error => {
    const failure=stepError(error);
    return new Response(JSON.stringify({privacy:[failure.message],privacy_stage:failure.stage}),
      {status:failure.status,headers:{'Content-Type':'application/json','Cache-Control':'no-store'}});
  };
  async function reviewRequest(path,options,stage) {
    let response;
    try {response=await originalFetch(path,options);} catch (_) {throw new PrivacyStepError(stage,503);}
    if(!response.ok) {
      let code;
      try {code=(await response.json())?.privacy_stage;} catch (_) {}
      // Refused before the one-time token was used: certainly nothing was sent.
      throw new PrivacyStepError(stage === 'approve' && ['daily_limit', 'request_changed', 'instructions_private'].includes(code) ? 'prepare' : stage,response.status,code);
    }
    try {return await response.json();} catch (_) {throw new PrivacyStepError(stage,502);}
  }
  const MAX_TEXT = 50000;
  const PLACEHOLDER = '[PRIVATE]';
  const CANCELLED = Symbol('cancelled');
  const wordChar = /[\p{L}\p{N}\p{M}_]/u;
  const wordTokens = (value) => value.normalize('NFKC').replaceAll(PLACEHOLDER,'').toLowerCase()
    .match(/[\p{L}\p{N}_]+|[^\p{L}\p{N}_\s]/gu) || [];
  // Mirrors the server rule: only shortening and masking, never new content.
  // The server stays authoritative; this only avoids burning a one-time token.
  function foreignWord(value, allowedTokens) {
    let at = 0;
    for (const token of wordTokens(value)) {
      while (at < allowedTokens.length && allowedTokens[at] !== token) at++;
      if (at === allowedTokens.length) return token;
      at++;
    }
    return null;
  }
  // Local reading aid only. No match never means that a text is clean.
  const hintPatterns = [
    /(?<![\p{L}\p{N}])(?:Herrn?|Frau|Familie|Dr\.|Prof\.)[ \t]+\p{Lu}[\p{L}\p{M}.-]*(?:[ \t]+\p{Lu}[\p{L}\p{M}-]+){0,2}/gu,
    /[\p{L}\p{N}._+-]+@[\p{L}\p{N}.-]+\.\p{L}{2,}/gu,
    /(?<![\p{L}\p{N}])(?:geb(?:oren)?\.?(?:[ \t]+am)?|Geburtstag)[ \t:]*\d{1,2}\.[ \t]?\d{1,2}\.[ \t]?\d{2,4}/giu,
    /(?<![\p{L}\p{N}])(?:Kunden|Vertrags|Versicherungs|Mitglieds|Patienten|Personal|Steuer|Konto|Depot)[- ]?(?:Nr|Nummer|ID)\.?[ \t]*[:#]?[ \t]*(?=[\p{L}/.-]*\d)[\p{L}\p{N}/.-]{3,}/giu,
    /(?<![\p{L}\p{N}.,-])\d{5}[ \t]+\p{Lu}[\p{L}\p{M}-]+/gu,
    /(?<![\p{L}\p{N}.,])(?!\d{4}-\d{2}-\d{2}(?!\d))\+?\d(?:[ /-]?\d){6,}(?![\p{L}\p{N}]|[.,]\d)/gu
  ];
  function findHints(value) {
    const found = [];
    for (const pattern of hintPatterns) for (const match of value.matchAll(pattern)) {
      const start = match.index, end = start + match[0].length;
      if (!found.some(hint => start < hint.end && end > hint.start)) found.push({start, end});
    }
    return found.sort((a, b) => a.start - b.start);
  }
  const placeholders = (value) => [...value.matchAll(/\[PRIVATE\]/g)].map(m => ({start: m.index, end: m.index + PLACEHOLDER.length}));
  // Whole words only: a half-masked word would be rejected as changed text.
  function wholeSelection(value, start, end) {
    while (start < end && /\s/.test(value[start])) start++;
    while (end > start && /\s/.test(value[end - 1])) end--;
    if (start >= end) return null;
    while (start > 0 && wordChar.test(value[start]) && wordChar.test(value[start - 1])) start--;
    while (end < value.length && wordChar.test(value[end - 1]) && wordChar.test(value[end])) end++;
    for (const mark of placeholders(value)) if (start < mark.end && end > mark.start) {
      start = Math.min(start, mark.start); end = Math.max(end, mark.end);
    }
    return {start, end, value: value.slice(start, end)};
  }
  // Every spot of the same phrase. Very short values stay limited to the selection.
  function sameSpots(text, selected) {
    if (/\[private\]/i.test(selected.value) || !/\p{L}{3,}|\d{5,}/u.test(selected.value)) return [selected];
    let source = selected.value.split(/\s+/).map(part => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
    if (wordChar.test(selected.value[0])) source = '(?<![\\p{L}\\p{N}\\p{M}_])' + source;
    if (wordChar.test(selected.value.at(-1))) source += '(?![\\p{L}\\p{N}\\p{M}_])';
    const spots = [];
    for (const match of text.matchAll(new RegExp('\\[PRIVATE\\]|' + source, 'giu'))) {
      if (match[0].toUpperCase() !== PLACEHOLDER) spots.push({start: match.index, end: match.index + match[0].length});
    }
    return spots.length ? spots : [selected];
  }
  const button = (label, cls, id) => {
    const element = node('button', label, cls);
    element.type = 'button'; if (id) element.id = id;
    return element;
  };

  // One dialog for the whole step: loading -> review -> sending -> error.
  function createReviewView(id) {
    const previousFocus = document.activeElement;
    const dialog = node('dialog', undefined, 'privacy-bridge-dialog');
    dialog.id = 'privacy-bridge-dialog';
    dialog.setAttribute('aria-labelledby', 'privacy-bridge-heading');
    const title = node('h2', 'Seite 1 wird vorbereitet', 'privacy-bridge-title');
    title.id = 'privacy-bridge-heading'; title.tabIndex = -1;
    const header = node('header', undefined, 'privacy-bridge-header');
    const main = node('div', undefined, 'privacy-bridge-main');
    const footer = node('footer', undefined, 'privacy-bridge-footer');
    const status = node('p', '', 'privacy-bridge-status');
    status.id = 'privacy-bridge-status'; status.setAttribute('role', 'status');
    const controls = node('div', undefined, 'privacy-bridge-controls');
    const cancel = button('Abbrechen', 'btn btn-outline-secondary', 'privacy-bridge-cancel');
    controls.append(cancel); footer.append(status, controls);
    header.append(title); dialog.append(header, main, footer);

    let phase = 'loading', closed = false, onEscape = null;
    const cleanups = [];
    let cancelNow, closedNow;
    const cancelled = new Promise(resolve => { cancelNow = () => resolve(CANCELLED); });
    const whenClosed = new Promise(resolve => { closedNow = resolve; });
    const say = (message, tone = '') => { status.textContent = message; status.dataset.tone = tone; };
    const show = () => {
      if (closed || dialog.isConnected && dialog.open) return;
      document.body.append(dialog); dialog.showModal();
    };
    const close = () => {
      if (closed) return; closed = true;
      for (const cleanup of cleanups) cleanup();
      dialog.close(); dialog.remove();
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected) previousFocus.focus();
      closedNow();
    };
    // While sending, closing only hides the dialog; the request keeps running.
    const dismiss = () => {
      if (phase === 'loading' || phase === 'review') cancelNow();
      close();
    };
    const listen = (target, name, handler) => {
      target.addEventListener(name, handler);
      cleanups.push(() => target.removeEventListener(name, handler));
    };
    cancel.addEventListener('click', dismiss);
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      if (!onEscape || onEscape()) dismiss();
    });
    // Browsers may close a dialog without a cancelable event.
    dialog.addEventListener('close', () => { if (!closed) dismiss(); });
    listen(window, 'popstate', () => { if (phase !== 'sending' && currentDocument() !== id) dismiss(); });

    main.append(node('p', 'Der Text der ersten PDF-Seite wird lokal gelesen und maskiert. Es wird nichts an Claude gesendet.'));
    say('Bitte warten …', 'busy');
    const timer = setTimeout(show, 250); // Cached results return without a flash.
    cleanups.push(() => clearTimeout(timer));

    function review(prepared, actions) {
      clearTimeout(timer);
      phase = 'review';
      return new Promise((resolve) => {
        cancelled.then(resolve);
        title.textContent = 'Bereinigten Text prüfen';
        const lead = node('p', undefined, 'privacy-bridge-lead');
        const model = node('span');
        const showModel = (name) => { model.textContent = typeof name === 'string' && /^Claude [\w. ]{1,30}$/.test(name) ? name : 'Claude'; };
        showModel(prepared.model);
        lead.append('Lies den Text von Seite 1 und maskiere, was persönlich ist. ', node('strong', 'Nur dieser Text'), ' geht beim Senden kostenpflichtig an ', model, '.');
        header.append(lead);

        // One bar offers only what fits the moment: the marked text, else the
        // yellow spots. Its height is fixed, so the text never moves below it.
        const bar = node('div', undefined, 'privacy-bridge-bar');
        bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', 'Text maskieren');
        const help = node('p', undefined, 'privacy-bridge-bar-text');
        help.id = 'privacy-bridge-help';
        const tools = node('div', undefined, 'privacy-bridge-tools');
        const mask = button('Maskieren', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-mask');
        const remember = button('Immer maskieren', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-remember');
        const next = button('Einzeln prüfen', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-next');
        const maskHints = button('Alle maskieren', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-mask-hints');
        const reset = button('Zurücksetzen', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-reset');
        const canRemember = Boolean(prepared.can_remember_exclusions && actions.remember);
        tools.append(mask); if (canRemember) tools.append(remember);
        tools.append(next, maskHints); bar.append(help, tools);

        // Colour names are written out, so the legend also works without colour.
        const under = node('div', undefined, 'privacy-bridge-under');
        const legend = node('ul', undefined, 'privacy-bridge-legend');
        legend.id = 'privacy-bridge-legend'; legend.setAttribute('aria-label', 'Bedeutung der Farben');
        for (const [name, cls, meaning] of [
          ['Grün', 'privacy-bridge-masked', 'maskiert'],
          ['Gelb', 'privacy-bridge-hint', 'noch lesbar, bitte prüfen']
        ]) {
          const entry = node('li');
          entry.append(node('span', name, cls), ' ' + meaning);
          legend.append(entry);
        }
        const zoom = button('Vergrößern', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-zoom'); zoom.hidden = true;
        const extras = node('div', undefined, 'privacy-bridge-tools'); extras.append(zoom, reset);
        under.append(legend, extras);
        const more = node('details', undefined, 'privacy-bridge-more');
        more.append(node('summary', 'Was wird übertragen?'),
          node('p', 'Nur der sichtbare Text von Seite 1, zusammen mit dem Prompt aus den Einstellungen. Nicht übertragen werden Dateien, der Originaltitel, weitere Seiten und RAG-Beispiele. Statt maskierter Stellen sieht Claude nur [PRIVATE].'),
          node('p', 'Gelb markiert wird nur, was automatisch auffällt. Alles ohne Farbe wird so gesendet, wie es dasteht. Du kannst Text löschen oder maskieren, aber nichts ergänzen.'),
          node('p', 'Im Original markierst du mit einem Klick auf ein Wort oder durch Ziehen. Das Bild selbst wird nie gesendet. Bei Scans zählt der erkannte Text: Er kann vom Bild abweichen.'),
          node('p', 'Der Absender muss lesbar bleiben, wenn er als Korrespondent vorgeschlagen werden soll.'));
        if (canRemember) more.append(node('p', '„Immer maskieren“ speichert den markierten Text zusätzlich als lokale Regel für alle künftigen Dokumente.'));

        const label = node('label', 'Text von Seite 1 für Claude', 'privacy-bridge-unseen');
        label.htmlFor = 'privacy-bridge-text';
        const editor = node('div', undefined, 'privacy-bridge-editor');
        const mirror = node('div', undefined, 'privacy-bridge-mirror'); mirror.setAttribute('aria-hidden', 'true');
        const text = node('textarea');
        text.id = 'privacy-bridge-text'; text.value = prepared.text;
        text.spellcheck = false; text.autocomplete = 'off';
        text.setAttribute('autocapitalize', 'off');
        text.setAttribute('aria-describedby', 'privacy-bridge-help privacy-bridge-legend');
        editor.append(mirror, text);
        // Page 1 next to the text, on narrow screens one of both at a time.
        const original = node('div', undefined, 'privacy-bridge-original'); original.id = 'privacy-bridge-original'; original.tabIndex = -1;
        original.setAttribute('role', 'group'); original.setAttribute('aria-label', 'Original, Seite 1. Mit der Tastatur bitte im Text markieren.');
        const panes = node('div', undefined, 'privacy-bridge-panes'); panes.append(original, editor);
        const views = node('div', undefined, 'privacy-bridge-views');
        views.setAttribute('role', 'group'); views.setAttribute('aria-label', 'Ansicht');
        const showOriginal = button('Original', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-view-original');
        const showText = button('Text für Claude', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-view-text');
        views.append(showOriginal, showText);
        const note = node('p', undefined, 'privacy-bridge-original-note'); note.id = 'privacy-bridge-original-note'; note.hidden = true;
        const expiry = node('div', undefined, 'privacy-bridge-expiry'); expiry.hidden = true;
        const expiryText = node('span');
        const renew = button('Prüfung erneuern', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-renew');
        expiry.append(expiryText, renew);
        main.replaceChildren(bar, views, label, panes, note, expiry, under, more);
        controls.replaceChildren(cancel);
        const send = button('Geprüften Text senden', 'btn btn-primary', 'privacy-bridge-send');
        controls.append(send);

        // prepared.text can use CRLF, the textarea never does.
        let baseline = text.value, baselineTokens = wordTokens(baseline);
        let hints = [], current = null, busy = false, locked = false, expired = false, warned = false, announced = false, accepted = false;
        let deadline = prepared.deadline;
        const selection = () => text.selectionEnd > text.selectionStart ? wholeSelection(text.value, text.selectionStart, text.selectionEnd) : null;
        const maskable = (selected) => Boolean(selected && selected.value !== PLACEHOLDER);
        const rememberable = (selected) => {
          if (!selected) return false;
          const value = selected.value.normalize('NFKC').replace(/\s+/g, ' ');
          return value.length >= 2 && value.length <= 500 && !value.toLowerCase().includes('[private]');
        };
        const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;
        let foreign = null;
        // `picking`: the last selection came from the page, so keep the focus
        // there instead of opening the keyboard for the text on touch screens.
        let sheet = null, view = 'original', picking = false, anchor = null;
        const wide = () => Boolean(window.matchMedia?.('(min-width: 64rem)').matches);
        const textShown = () => view === 'text' || wide();
        const focusWork = () => (picking || !textShown() ? original : text).focus({preventScroll: true});
        const setView = (value) => {
          view = panes.dataset.view = value;
          zoom.hidden = !sheet || !(value === 'original' || wide());
          showOriginal.setAttribute('aria-pressed', String(value === 'original')); showText.setAttribute('aria-pressed', String(value === 'text'));
        };
        const paintSelection = () => {
          if (!sheet) return;
          const selected = selection();
          sheet.words.forEach((word, index) => {
            const {state, start, end} = sheet.spots[index], open = state === 'open';
            const inside = open && selected && start < selected.end && end > selected.start;
            word.element.className = `privacy-bridge-word${state === 'masked' ? ' privacy-bridge-masked' : state === 'unsure' ? ' privacy-bridge-unsure' : ''}${open && hints.some(hint => start < hint.end && end > hint.start) ? ' privacy-bridge-hint' : ''}${inside ? ' privacy-bridge-picked' : ''}`;
          });
        };
        const paintPage = () => {
          if (!sheet) return;
          const found = sheet.locate(sheet.words.map(word => word.text), text.value);
          sheet.spots = found.words;
          const unsure = found.words.filter(word => word.state === 'unsure').length;
          note.hidden = !found.missing && !unsure;
          note.textContent = found.missing ? `${plural(found.missing, 'Textteil wird', 'Textteile werden')} gesendet, ${found.missing === 1 ? 'ist' : 'sind'} im Original aber nicht zu finden. Bitte den Text für Claude lesen.`
            : unsure ? 'Grau umrandete Stellen sind nicht sicher zugeordnet. Bitte im Text für Claude prüfen.' : '';
          paintSelection();
        };
        const refreshButtons = () => {
          const selected = selection(), frozen = busy || locked;
          mask.disabled = frozen || !maskable(selected);
          remember.disabled = frozen || expired || foreign !== null || !rememberable(selected);
          reset.disabled = frozen || text.value === baseline;
          reset.hidden = text.value === baseline;
          next.disabled = maskHints.disabled = frozen || !hints.length;
          send.disabled = frozen || expired || foreign !== null || !text.value.trim() || text.value.length > MAX_TEXT;
          text.readOnly = frozen;
          const marked = maskable(selected), stepping = Boolean(marked && current && selected.start <= current.start && selected.end >= current.end);
          mask.hidden = remember.hidden = !marked;
          maskHints.hidden = marked || !hints.length;
          next.hidden = marked ? !stepping || hints.length < 2 : !hints.length;
          next.textContent = stepping ? 'Überspringen' : 'Einzeln prüfen';
          bar.dataset.tone = hints.length && (stepping || !marked) ? 'hint' : '';
          help.textContent = marked
            ? `${stepping ? `Stelle ${hints.indexOf(current) + 1} von ${hints.length}` : 'Markiert'}: „${selected.value.replace(/\s+/g, ' ').slice(0, 200)}“`
            : hints.length ? `${plural(hints.length, 'gelbe Stelle ist', 'gelbe Stellen sind')} vielleicht persönlich.`
            : 'Keine gelben Stellen. Bitte trotzdem alles lesen und Persönliches markieren.';
          paintSelection();
        };
        const render = () => {
          const value = text.value, marks = placeholders(value);
          hints = findHints(value).filter(hint => !marks.some(mark => hint.start < mark.end && hint.end > mark.start));
          foreign = foreignWord(value, baselineTokens);
          const parts = []; let at = 0;
          for (const spot of [...marks.map(m => ({...m, cls: 'privacy-bridge-masked'})), ...hints.map(h => ({...h, cls: 'privacy-bridge-hint', hint: h}))].sort((a, b) => a.start - b.start)) {
            const element = node('mark', value.slice(spot.start, spot.end), spot.cls);
            if (spot.hint) spot.hint.element = element;
            parts.push(value.slice(at, spot.start), element); at = spot.end;
          }
          mirror.replaceChildren(...parts, value.slice(at) + '\n');
          current = null; accepted = false; send.textContent = 'Geprüften Text senden';
          text.setAttribute('aria-invalid', String(foreign !== null));
          paintPage();
          refreshButtons();
        };
        const problem = () => foreign !== null ? `Nur löschen oder maskieren: „${foreign.slice(0, 40)}“ steht so nicht im ursprünglichen Text.`
          : !text.value.trim() ? 'Der Text ist leer und kann nicht gesendet werden.'
          : text.value.length > MAX_TEXT ? 'Der Text ist zu lang.' : '';
        const edited = () => {
          warned = false; render();
          if (locked || busy) return;
          const message = problem();
          if (message !== status.textContent) say(message, message ? 'error' : '');
        };
        const replaceText = (value) => {
          text.value = value; baseline = text.value; baselineTokens = wordTokens(baseline); render();
        };
        // insertText keeps the browser's own undo history intact, but takes
        // seconds for very long ranges. Those are replaced directly instead.
        const insert = (start, end, value) => {
          const typed = !picking && textShown();
          if (typed) text.focus(); text.setSelectionRange(start, end);
          const quick = typed && Math.max(end - start, value.length) <= 8000;
          if (!quick || !document.execCommand?.(value ? 'insertText' : 'delete', false, value)) text.setRangeText(value, start, end, 'end');
        };
        const reveal = () => {
          if (current) editor.scrollTop = current.element.offsetTop - editor.clientHeight / 2;
          const spot = current || selection();
          const word = spot && sheet?.words.find((_, index) => sheet.spots[index].state === 'open' && sheet.spots[index].start < spot.end && sheet.spots[index].end > spot.start);
          if (!word) return;
          original.scrollTop = word.element.offsetTop - original.clientHeight / 2;
          original.scrollLeft = word.element.offsetLeft - original.clientWidth / 2;
        };
        const select = (hint) => {
          if (current?.element) current.element.className = 'privacy-bridge-hint';
          current = hint; hint.element.className = 'privacy-bridge-hint privacy-bridge-current';
          text.setSelectionRange(hint.start, hint.end);
          refreshButtons(); reveal();
        };
        next.addEventListener('click', () => {
          if (next.disabled) return;
          const following = hints.find(hint => hint.start >= (current ? current.end : text.selectionEnd)) || hints[0];
          select(following);
          if (next.hidden) mask.focus();
          say(help.textContent, 'unseen'); // Visible in the bar already.
        });
        mask.addEventListener('click', () => {
          const selected = selection();
          if (mask.disabled || !maskable(selected)) return;
          const fromHint = current, value = text.value, spots = sameSpots(value, selected);
          const first = spots[0].start, last = spots.at(-1).end;
          let replacement = '', at = first;
          for (const spot of spots) { replacement += value.slice(at, spot.start) + PLACEHOLDER; at = spot.end; }
          insert(first, last, replacement); edited();
          const position = selected.start; // Continue from here, not from the end.
          const following = fromHint && (hints.find(hint => hint.start >= position) || hints[0]);
          if (following) { select(following); mask.focus(); } else focusWork();
          const message = problem();
          say(message || `${plural(spots.length, 'Stelle', 'Stellen')} maskiert.${following ? ' Die nächste gelbe Stelle ist ausgewählt.' : ''}`, message ? 'error' : 'success');
        });
        maskHints.addEventListener('click', () => {
          if (maskHints.disabled) return;
          const value = text.value, count = hints.length, spots = [];
          for (const hint of hints) {
            const spot = wholeSelection(value, hint.start, hint.end), before = spots.at(-1);
            if (!spot) continue;
            if (before && spot.start < before.end) before.end = Math.max(before.end, spot.end);
            else spots.push({start: spot.start, end: spot.end});
          }
          const first = spots[0].start, last = spots.at(-1).end;
          let replacement = '', at = first;
          for (const spot of spots) { replacement += value.slice(at, spot.start) + PLACEHOLDER; at = spot.end; }
          insert(first, last, replacement); edited();
          text.setSelectionRange(0, 0); editor.scrollTop = original.scrollTop = 0; refreshButtons(); focusWork();
          const message = problem();
          say(message || `${plural(count, 'Stelle', 'Stellen')} maskiert. Bitte trotzdem den ganzen Text lesen; auch der Absender kann betroffen sein.`, message ? 'error' : 'success');
        });
        reset.addEventListener('click', () => {
          if (reset.disabled) return;
          insert(0, text.value.length, baseline); edited();
          text.setSelectionRange(0, 0); editor.scrollTop = original.scrollTop = 0; refreshButtons(); focusWork();
          say('Deine Änderungen wurden zurückgesetzt.');
        });
        remember.addEventListener('click', async () => {
          const selected = selection();
          if (remember.disabled || !rememberable(selected)) return;
          // An uncertain rule write must never reuse the old approval token.
          busy = true; locked = true; refreshButtons();
          say('Die Regel wird ausschließlich lokal gespeichert …', 'busy');
          const asked = Date.now();
          try {
            const result = await actions.remember(prepared.review_token, text.value, selected.value);
            if (typeof result.text !== 'string' || result.text.length > MAX_TEXT || typeof result.review_token !== 'string' || result.review_token.length !== 43) throw new PrivacyStepError('remember', 502);
            if (closed) return;
            prepared.review_token = result.review_token;
            deadline = actions.deadline(asked, result.expires_in); expired = false; announced = false;
            locked = false; busy = false; replaceText(result.text); tick(); focusWork();
            say('Regel lokal gespeichert und angewendet. Bitte den gesamten Text erneut prüfen. Andere Schreibweisen separat markieren.', 'success');
          } catch (_) {
            busy = false; if (closed) return;
            tick(); refreshButtons();
            say('Speichern nicht sicher bestätigt. Senden ist gesperrt; es wurde nichts an Claude gesendet. Bitte die Prüfung erneuern.', 'error');
          }
        });
        renew.addEventListener('click', async () => {
          if (busy) return;
          const restore = locked;
          busy = true; renew.disabled = true; refreshButtons(); say('Die Prüfung wird lokal erneuert …', 'busy');
          try {
            const fresh = await actions.prepare();
            if (closed) return;
            if (fresh.cached) {
              locked = true;
              say('Für dieses Dokument liegt bereits ein Ergebnis vor. Bitte schließen und „Vorschlagen“ erneut wählen.', 'error');
              return;
            }
            const old = baseline;
            prepared.review_token = fresh.review_token; prepared.csrf_token = fresh.csrf_token;
            showModel(fresh.model); deadline = fresh.deadline; expired = false; announced = false; locked = false;
            const same = fresh.text.replace(/\r\n?/g, '\n') === old;
            if (restore || !same) { replaceText(fresh.text); loadOriginal(); }
            say(restore || !same ? 'Der Text wurde neu geladen. Bitte vollständig erneut prüfen.' : 'Prüfung erneuert. Deine Änderungen sind erhalten.', 'success');
          } catch (error) {
            if (!closed) say(stepError(error).message, 'error');
          } finally {
            busy = false; renew.disabled = false;
            if (!closed) { tick(); refreshButtons(); if (expiry.hidden) focusWork(); }
          }
        });
        const tick = () => {
          const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
          expiry.hidden = left > 120 && !locked;
          expiryText.textContent = locked ? 'Senden ist gesperrt.'
            : left ? `Die Prüfung läuft in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} Minuten ab.` : 'Die Prüfung ist abgelaufen.';
          if (busy || locked) return;
          if (left && left <= 120 && !announced) { announced = true; say('Die Prüfung läuft in Kürze ab. Du kannst sie ohne Verlust deiner Änderungen erneuern.'); }
          if (!left && !expired) { expired = true; refreshButtons(); say('Die Prüfung ist abgelaufen. Bitte erneuern; deine Änderungen bleiben erhalten.', 'error'); }
        };
        const wordAt = (event) => {
          const element = document.elementFromPoint(event.clientX, event.clientY)?.closest('.privacy-bridge-word');
          return element && original.contains(element) ? Number(element.dataset.word) : null;
        };
        // Like a highlighter: always one run of text, exactly what is shown.
        const pick = (from, to) => {
          const run = sheet.spots.slice(Math.min(from, to), Math.max(from, to) + 1).filter(spot => spot.state === 'open');
          if (!run.length) return;
          if (current?.element) current.element.className = 'privacy-bridge-hint';
          current = null; picking = true;
          text.setSelectionRange(Math.min(...run.map(spot => spot.start)), Math.max(...run.map(spot => spot.end)));
          refreshButtons();
        };
        original.addEventListener('pointerdown', (event) => {
          if (!sheet || busy || locked || event.button) return;
          anchor = wordAt(event); if (anchor === null) return;
          const {state} = sheet.spots[anchor];
          if (state === 'masked') say('Diese Stelle ist schon maskiert.');
          else if (state === 'unsure') say('Diese Stelle ist nicht sicher zugeordnet. Bitte im Text für Claude markieren.');
          else { say(''); pick(anchor, anchor); }
        });
        original.addEventListener('pointermove', (event) => {
          if (anchor === null || !event.buttons) return;
          const word = wordAt(event); if (word !== null) pick(anchor, word);
        });
        for (const name of ['pointerup', 'pointercancel']) listen(window, name, () => { anchor = null; });
        for (const name of ['pointerdown', 'keydown']) text.addEventListener(name, () => { picking = false; });
        showOriginal.addEventListener('click', () => { setView('original'); reveal(); });
        zoom.addEventListener('click', () => {
          const large = original.dataset.zoom !== 'large';
          original.dataset.zoom = large ? 'large' : ''; zoom.textContent = large ? 'Ganze Seite' : 'Vergrößern'; reveal();
        });
        showText.addEventListener('click', () => { setView('text'); picking = false; reveal(); });

        let loading = null;
        const loadOriginal = async () => {
          loading?.abort(); const run = loading = new AbortController();
          sheet = null; note.hidden = true; setView('original'); panes.dataset.original = 'loading'; views.hidden = false;
          dialog.classList?.add('privacy-bridge-with-original');
          original.replaceChildren(node('p', 'Original wird geladen …'));
          try {
            const {openOriginal, locate} = await import('/privacy-bridge/original.mjs');
            const {canvas, words} = await openOriginal(id, actions.headers, run.signal, originalFetch);
            if (closed || run.signal.aborted) return;
            const paper = node('div', undefined, 'privacy-bridge-paper');
            canvas.setAttribute('role', 'img'); canvas.setAttribute('aria-label', 'Seite 1 des Originals');
            words.forEach((word, index) => {
              word.element = node('span', undefined, 'privacy-bridge-word'); word.element.dataset.word = index;
              for (const side of ['left', 'top', 'width', 'height']) word.element.style[side] = `${(word[side] * 100).toFixed(3)}%`;
            });
            paper.append(canvas, ...words.map(word => word.element)); original.replaceChildren(paper);
            sheet = {words, locate}; panes.dataset.original = 'ready'; paintPage(); setView(view); reveal();
          } catch (_) {
            if (closed || run.signal.aborted) return;
            // The text alone is enough to review; it never depends on the page.
            sheet = null; panes.dataset.original = 'none'; views.hidden = true; setView('text');
            dialog.classList?.remove('privacy-bridge-with-original');
            note.textContent = 'Das Original lässt sich hier nicht anzeigen. Bitte im Text prüfen.'; note.hidden = false;
          }
        };
        cleanups.push(() => loading?.abort());
        const interval = setInterval(tick, 1000); cleanups.push(() => clearInterval(interval));
        text.addEventListener('input', edited);
        const selectionChanged = () => { if (phase === 'review') refreshButtons(); };
        for (const name of ['select', 'keyup', 'mouseup']) text.addEventListener(name, selectionChanged);
        listen(document, 'selectionchange', selectionChanged); // Touch selection handles.
        onEscape = () => {
          if (phase !== 'review' || warned || text.value === baseline) return true;
          warned = true; say('Deine Änderungen gehen verloren. Zum Schließen erneut Esc drücken.', 'error'); return false;
        };
        send.addEventListener('click', (event) => {
          tick();
          if (send.disabled || phase !== 'review' || accepted && event?.detail > 1) return; // A double click is one decision.
          if (currentDocument() !== id) { dismiss(); return; }
          if (prepared.confirm_hints && hints.length && !accepted) {
            const spots = hints.length; select(hints[0]);
            accepted = true; send.textContent = 'Trotzdem senden';
            say(`${spots === 1 ? 'Eine gelb markierte Stelle ist' : `${spots} gelb markierte Stellen sind`} noch lesbar und ${spots === 1 ? 'würde' : 'würden'} mitgesendet. Maskieren oder mit „Trotzdem senden“ bestätigen.`, 'error');
            return;
          }
          phase = 'sending'; clearInterval(interval);
          busy = true; refreshButtons(); renew.disabled = true; expiry.hidden = true;
          cancel.textContent = 'Ausblenden';
          say('Text wird an Claude gesendet. Das kann einige Sekunden dauern …', 'busy'); cancel.focus();
          resolve(text.value);
        });
        loadOriginal(); render(); say(''); show(); focusWork(); text.setSelectionRange(0, 0); editor.scrollTop = 0; tick();
      });
    }
    async function fail(error) {
      clearTimeout(timer);
      if (closed) return;
      phase = 'error'; onEscape = null;
      title.textContent = error.stage === 'approve' ? 'Ausgang nicht bestätigt' : 'Textprüfung nicht verfügbar';
      const alert = node('p', error.message, 'privacy-bridge-alert'); alert.setAttribute('role', 'alert');
      header.replaceChildren(title); main.replaceChildren(alert); controls.replaceChildren(cancel);
      cancel.textContent = 'Schließen'; say(''); show(); cancel.focus();
      await whenClosed;
    }
    // Resolves only after an explicit click; every other way out cancels.
    function askRestart(code) {
      clearTimeout(timer);
      return new Promise((resolve) => {
        cancelled.then(resolve);
        phase = 'review';
        const [heading, reason, action, note = '„Neu beginnen“ verwirft nur den alten KI-Vorschlag. Das Dokument bleibt unverändert und lässt sich danach wieder normal bearbeiten. Ein neuer Vorschlag kostet erneut und wird erst gesendet, wenn du den Text freigibst.'] = restarts[code];
        const go = button(action, 'btn btn-primary', 'privacy-bridge-restart');
        title.textContent = heading;
        main.replaceChildren(node('p', reason), node('p', note, 'privacy-bridge-restart-note'));
        go.addEventListener('click', () => {
          if (go.disabled) return;
          go.disabled = true; phase = 'loading'; say('Seite 1 wird lokal neu eingelesen …', 'busy'); resolve(true);
        });
        controls.replaceChildren(cancel, go); say(''); show(); cancel.focus();
      });
    }
    return {review, fail, close, cancelled, askRestart};
  }
  async function obtainReceipt(id, capturedHeaders) {
    if (!deliberate(id)) return null; // No automatic dialogs or LLM calls on open.
    // A repeated click joins the running step and can never send a second time.
    if (activeReview) return activeReview.id === id ? activeReview.operation : null;
    const operation = (async () => {
      const headers = new Headers();
      const auth = capturedHeaders.get('authorization');
      if (auth) headers.set('Authorization', auth);
      const path = `/api/documents/${id}/privacy_review/`;
      const deadline = (asked, seconds) => asked + (Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds, 600) : 600) * 1000 - 5000;
      const prepare = async () => {
        const asked = Date.now();
        const value = await reviewRequest(path, {credentials: 'same-origin', headers, cache: 'no-store'}, 'prepare');
        if (typeof value.csrf_token !== 'string' || value.csrf_token.length < 32) throw new PrivacyStepError('prepare', 502);
        if (value.cached && typeof value.receipt === 'string' && value.receipt.length === 43) return value;
        if (typeof value.text !== 'string' || typeof value.review_token !== 'string' || value.review_token.length !== 43) throw new PrivacyStepError('prepare', 502);
        value.cached = false; value.deadline = deadline(asked, value.expires_in);
        return value;
      };
      const post = (target, csrf, body, stage) => {
        const local = new Headers(headers);
        local.set('Content-Type', 'application/json'); local.set('X-CSRFToken', csrf);
        return reviewRequest(target, {method: 'POST', credentials: 'same-origin', headers: local, cache: 'no-store', body: JSON.stringify(body)}, stage);
      };
      const view = createReviewView(id);
      try {
        let prepared;
        try { prepared = await Promise.race([prepare(), view.cancelled]); }
        catch (error) {
          const csrf = (document.cookie || '').match(/(?:^|;\s*)csrftoken=([A-Za-z0-9]{32,64})(?:;|$)/)?.[1];
          if (!Object.hasOwn(restarts, error.code) || !csrf) throw error;
          if (await view.askRestart(error.code) === CANCELLED) throw new PrivacyStepError('cancel', 409);
          receipts.delete(id);
          prepared = await Promise.race([post(path, csrf, {restart: error.code}, 'prepare').then(prepare), view.cancelled]);
        }
        if (prepared === CANCELLED) throw new PrivacyStepError('cancel', 409);
        if (prepared.cached) {
          receipts.set(id, {receipt: prepared.receipt, csrf: prepared.csrf_token});
          return prepared.receipt;
        }
        const text = await view.review(prepared, {prepare, deadline, headers,
          remember: (review_token, text, value) => post(`/api/documents/${id}/privacy_exclusion/`, prepared.csrf_token, {review_token, text, value}, 'remember')});
        if (text === CANCELLED) throw new PrivacyStepError('cancel', 409);
        const value = await post(path, prepared.csrf_token, {review_token: prepared.review_token, text}, 'approve');
        if (typeof value.receipt !== 'string' || value.receipt.length !== 43) throw new PrivacyStepError('approve', 502);
        receipts.set(id, {receipt: value.receipt, csrf: prepared.csrf_token});
        return value.receipt;
      } catch (error) {
        const failure = stepError(error);
        if (failure.stage !== 'cancel') await view.fail(failure);
        throw failure;
      } finally { view.close(); }
    })();
    activeReview = {id, operation};
    try { return await operation; } finally { activeReview = null; }
  }
  const saveDocument = (url,method) => {
    try {
      const parsed=new URL(url,location.href);
      if(parsed.origin!==location.origin || !['PATCH','PUT'].includes(String(method).toUpperCase()))return null;
      return (parsed.pathname.match(/^\/api\/documents\/(\d+)\/$/) || [])[1] || null;
    } catch(_){return null;}
  };
  const manualFields=new Set(['content','storage_path','archive_serial_number','custom_fields','owner','set_permissions']);
  const forgetReceipt=id=>{receipts.delete(id);correspondentHints.delete(id);renderCorrespondent();};
  const manualHeaders=headers=>{
    const result=new Headers(headers);
    for(const key of ['X-Privacy-Receipt','X-Privacy-Save','X-Privacy-Flow-Failure'])result.delete(key);
    result.set('Content-Type','application/json');result.set('X-Privacy-Manual-After-AI','1');return result;
  };
  async function obtainSave(id,body,capturedHeaders) {
    const entry=receipts.get(id);if(!entry)return null;
    const headers=new Headers(capturedHeaders);
    headers.set('Content-Type','application/json');headers.set('X-CSRFToken',entry.csrf);
    let changes;
    try {changes=JSON.parse(body);} catch(_){throw new PrivacyStepError('save-prepare',400);}
    if(!changes || typeof changes!=='object' || Array.isArray(changes))throw new PrivacyStepError('save-prepare',400);
    const manual={id:changes.id};const ai={};
    for(const [key,value] of Object.entries(changes)) {
      if(manualFields.has(key))manual[key]=value;else ai[key]=value;
    }
    const prepared=await reviewRequest(`/api/documents/${id}/privacy_save_review/`,{method:'POST',credentials:'same-origin',headers,cache:'no-store',body:JSON.stringify({receipt:entry.receipt,changes:ai})},'save-prepare');
    if(typeof prepared.save_token!=='string' || prepared.save_token.length!==43 || !prepared.changes)throw new PrivacyStepError('save-prepare',502);
    // The first write retains the strict AI allowlist. Only after its verified
    // success can the original human edit travel through normal Paperless.
    if(Object.keys(manual).length>1) {
      manual.remove_inbox_tags=false;
      return {...prepared,manual_changes:manual};
    }
    return prepared;
  }
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    records.set(this,{id:aiDocument(url,method),saveId:saveDocument(url,method),headers:new Headers(),sent:false,aborted:false,method:String(method).toUpperCase(),url:String(url)});
    return xhrOpen.call(this,method,url,...rest);
  };
  XMLHttpRequest.prototype.setRequestHeader = function(name,value) {
    const record=records.get(this);if(record)record.headers.set(name,value);
    return xhrHeader.call(this,name,value);
  };
  XMLHttpRequest.prototype.abort = function() {
    const record=records.get(this);if(record)record.aborted=true;
    return xhrAbort.call(this);
  };
  XMLHttpRequest.prototype.send = function(body) {
    const record=records.get(this);
    if(!record || (!record.id && !(record.saveId && receipts.has(record.saveId))))return xhrSend.call(this,body);
    const execute = payload => {
      if(record.sent || record.aborted || this.readyState!==1)return;
      record.sent=true;xhrSend.call(this,payload);
    };
    if(record.id){
      this.addEventListener('load',()=>{
        if(this.status>=200 && this.status<300) {
          try {captureCorrespondent(record.id,this.responseType==='json'?this.response:JSON.parse(this.responseText));} catch (_) {}
        }
      },{once:true});
      obtainReceipt(record.id,record.headers).then(receipt=>{
        if(record.aborted)return;
        if(receipt)xhrHeader.call(this,'X-Privacy-Receipt',receipt);
        execute(body);
      }).catch(error=>{
        const failure=stepError(error);
        if(!record.aborted)xhrHeader.call(this,'X-Privacy-Flow-Failure',`${failure.stage}:${failure.status}`);
        execute(body);
      });
    }else{
      const entry=receipts.get(record.saveId);
      obtainSave(record.saveId,body,record.headers).then(async prepared=>{
        if(record.aborted)return;
        if(prepared?.manual_changes) {
          const headers=new Headers(record.headers);headers.set('X-Privacy-Receipt',entry.receipt);
          headers.set('X-Privacy-Save',prepared.save_token);headers.set('X-CSRFToken',entry.csrf);headers.set('Content-Type','application/json');
          let first;
          try {first=await originalFetch(record.url,{method:record.method,credentials:'same-origin',headers,body:JSON.stringify(prepared.changes)});} catch(_){throw new PrivacyStepError('save-write',503);}
          if(!first.ok)throw new PrivacyStepError('save-write',first.status);
          forgetReceipt(record.saveId);
          if(record.aborted)return;
          xhrHeader.call(this,'X-Privacy-Manual-After-AI','1');
          if(!record.headers.has('X-CSRFToken'))xhrHeader.call(this,'X-CSRFToken',entry.csrf);
          execute(JSON.stringify(prepared.manual_changes));
          return;
        }
        xhrHeader.call(this,'X-Privacy-Receipt',entry.receipt);
        if(prepared){xhrHeader.call(this,'X-Privacy-Save',prepared.save_token);body=JSON.stringify(prepared.changes);}
        this.addEventListener('load',()=>{if(this.status>=200 && this.status<300)forgetReceipt(record.saveId);},{once:true});
        execute(body);
      }).catch(error=>{
        const failure=stepError(error);
        if(!record.aborted){xhrHeader.call(this,'X-Privacy-Receipt',entry.receipt);xhrHeader.call(this,'X-Privacy-Flow-Failure',`${failure.stage}:${failure.status}`);}
        execute(body);
      });
    }
  };
  window.fetch = async function(input,init) {
    const request=input instanceof Request?input:new Request(new URL(input,location.href),init);
    const method=init?.method || request.method;
    const id=aiDocument(request.url,method);
    const saveId=saveDocument(request.url,method);
    if(!id && !(saveId && receipts.has(saveId))) {
      const response=await originalFetch(input,init);
      notePaperlessAi(request.url,response);
      return response;
    }
    const headers=new Headers(init?.headers || request.headers);
    if(id){
      let receipt=null;
      try{receipt=await obtainReceipt(id,headers);}catch(error){return failureResponse(error);}
      if(receipt)headers.set('X-Privacy-Receipt',receipt);
      const response=await originalFetch(input,{...init,headers});
      if(response.ok) {try {captureCorrespondent(id,await response.clone().json());} catch (_) {}}
      return response;
    }
    const entry=receipts.get(saveId);headers.set('X-Privacy-Receipt',entry.receipt);headers.set('X-CSRFToken',entry.csrf);
    let prepared=null;
    try{prepared=await obtainSave(saveId,init?.body ?? await request.clone().text(),headers);}catch(error){return failureResponse(error);}
    const options={...init,headers};
    if(prepared){headers.set('X-Privacy-Save',prepared.save_token);options.body=JSON.stringify(prepared.changes);}
    let response;
    try {response=await originalFetch(input,options);} catch(error) {
      if(prepared?.manual_changes)return failureResponse(new PrivacyStepError('save-write',503));
      throw error;
    }
    if(!response.ok)return response;
    forgetReceipt(saveId);
    if(prepared?.manual_changes) {
      if((init?.signal || request.signal)?.aborted)return failureResponse(new PrivacyStepError('manual-save',409));
      try {
        return await originalFetch(request.url,{...init,method,credentials:'same-origin',signal:init?.signal || request.signal,headers:manualHeaders(headers),body:JSON.stringify(prepared.manual_changes)});
      } catch(_) {return failureResponse(new PrivacyStepError('manual-save',409));}
    }
    return response;
  };
  // Only the gateway sets this header. The chat needs Paperless' own AI.
  function notePaperlessAi(url,response) {
    const parsed=new URL(url,location.href),state=response.headers.get('X-Privacy-Paperless-AI');
    if(parsed.origin===location.origin && parsed.pathname==='/api/ui_settings/' && state)document.documentElement.dataset.privacyBridgePaperlessAi=state;
  }
  function captureCorrespondent(id,value) {
    const names=value?.suggested_correspondents;
    if(!Array.isArray(names) || names.length>20 || names.some(v=>typeof v!=='string' || !v.trim() || v.length>128))return;
    correspondentHints.set(id,[...new Set(names)]);
    if(correspondentHints.size>20)correspondentHints.delete(correspondentHints.keys().next().value);
    renderCorrespondent();
  }
  function renderCorrespondent() {
    const id=currentDocument(),names=correspondentHints.get(id) || [];
    const existing=document.getElementById('privacy-bridge-correspondent');
    const host=document.querySelector('pngx-input-select[formcontrolname="correspondent"]');
    if(!names.length || !host) {if(existing)existing.remove();return;}
    const key=JSON.stringify([id,names]);
    if(existing && existing.dataset.key===key)return;
    if(existing)existing.remove();
    const note=node('div',undefined,'privacy-bridge-correspondent-note');note.id='privacy-bridge-correspondent';note.dataset.key=key;
    note.append(node('strong','Vorgeschlagener Korrespondent: '+names.join(', ')),node('p','Diesen Namen bei Bedarf im Feld Korrespondent auswählen oder dort als neuen Eintrag anlegen.','small'));
    host.append(note);
  }
  // The settings are an ordinary page inside Paperless: same frame, own address,
  // working back button. The fragment keeps Angular on a route that it knows.
  const PAGE = 'privacy-bridge-page', ADDRESS = '#privacy-bridge';
  const onPage = () => location.pathname === '/config' && location.hash === ADDRESS;
  let wanted = 0, unsaved = new Set(), formerTitle = '';
  function openPage() {
    wanted = Date.now() + 5000;
    // Paperless navigates itself and asks about its own unsaved changes first.
    document.querySelector('nav a.nav-link[href$="/config"]:not(#privacy-bridge-sidebar-link)')?.click();
    renderPage();
  }
  function renderPage() {
    if (wanted && location.pathname === '/config') {
      const due = Date.now() < wanted; wanted = 0;
      if (due && !onPage()) location.hash = ADDRESS;
    }
    const page = document.getElementById(PAGE), main = document.querySelector('main');
    if (!onPage()) {
      if (!page) return;
      page.remove(); unsaved = new Set(); delete document.documentElement.dataset.privacyBridgePage;
      if (document.title === 'Privacy Bridge - Paperless-ngx') document.title = formerTitle;
    } else {
      // Paperless sets its own title a little later, therefore on every check.
      if (document.title !== 'Privacy Bridge - Paperless-ngx') { formerTitle = document.title; document.title = 'Privacy Bridge - Paperless-ngx'; }
      if (!page && main) { document.documentElement.dataset.privacyBridgePage = 'open'; main.append(createPage()); }
    }
    document.getElementById('privacy-bridge-sidebar-link')?.classList.toggle('active', onPage());
  }
  // Paperless shows its own configuration link only to permitted users.
  function sidebarEntry() {
    if (document.getElementById('privacy-bridge-sidebar')) return;
    const item = document.querySelector('nav a.nav-link[href$="/config"]')?.closest('li');
    if (!item) return;
    // A copy keeps the scoped styles of Paperless, but none of its handlers.
    const entry = item.cloneNode(true); entry.id = 'privacy-bridge-sidebar';
    const link = entry.querySelector('a'); link.id = 'privacy-bridge-sidebar-link'; link.title = 'Privacy Bridge';
    link.setAttribute('href', '/config' + ADDRESS); link.classList.remove('active');
    const icon = link.querySelector('svg');
    if (icon) { icon.setAttribute('viewBox', '0 0 16 16'); icon.innerHTML = '<path d="M8 1.2 13.5 3v4.6c0 3.3-2.2 5.8-5.5 7.2-3.3-1.4-5.5-3.9-5.5-7.2V3L8 1.2Zm0 1.1L3.5 3.7v3.9c0 2.7 1.7 4.8 4.5 6.1 2.8-1.3 4.5-3.4 4.5-6.1V3.7L8 2.3Zm2.6 3.3.8.7-3.9 4.2-2.1-2 .7-.8 1.4 1.3 3.1-3.4Z" fill="currentColor"/>'; }
    const text = link.querySelector('span'); if (text) text.textContent = 'Privacy Bridge';
    link.addEventListener('click', (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey) return;
      event.preventDefault(); if (!onPage()) openPage();
    });
    item.after(entry);
  }
  function configurationNotice() {
    if (location.pathname !== '/config' || document.getElementById('privacy-bridge-configuration-note')) return;
    const heading = document.querySelector('pngx-config h3');
    if (!heading) return;
    const note = node('p', 'Vorschläge für Dokumente kommen von Claude. Die KI auf dieser Seite ist nur für Chat und Suchindex zuständig und kann ausgeschaltet bleiben. ', 'privacy-bridge-configuration-note');
    const link = node('a', 'Zu den Einstellungen der Privacy Bridge'); link.id = 'privacy-bridge-open-page';
    link.addEventListener('click', (event) => { event.preventDefault(); location.hash = ADDRESS; renderPage(); });
    link.setAttribute('href', '/config' + ADDRESS); note.append(link);
    note.id = 'privacy-bridge-configuration-note'; heading.after(note);
  }
  const pageErrors = {
    settings_invalid: 'Die Eingabe ist ungültig. Es wurde nichts gespeichert.',
    settings_changed: 'Die Angaben wurden inzwischen an anderer Stelle geändert. Es wurde nichts gespeichert. Bitte abbrechen und erneut bearbeiten.',
    privacy_administrator: 'Diese Einstellungen dürfen nur Paperless-Administratoren verwalten.',
    paperless_permission: 'Bitte neu bei Paperless anmelden.',
    api_key_format: 'Das ist kein gültiger API-Schlüssel. Er beginnt mit „sk-ant-“; Admin-Schlüssel funktionieren hier nicht.',
    api_key_rejected: 'Anthropic hat den Schlüssel abgelehnt. Er ist falsch, abgelaufen, deaktiviert oder ohne Berechtigung.',
    api_key_workspace: 'Der Schlüssel gilt für die ganze Organisation. Bitte in der Claude Console einen Schlüssel für genau einen Arbeitsbereich anlegen.',
    api_key_model: 'Der Schlüssel hat keinen Zugriff auf das gewählte Modell.',
    model_unavailable: 'Dein Schlüssel hat keinen Zugriff auf dieses Modell. Es wurde nichts gespeichert.',
    instructions_private: 'Der Prompt enthält private Angaben. Er geht bei jeder Anfrage mit. Es wurde nichts gespeichert.',
    api_key_unavailable: 'Der Schlüssel konnte nicht geprüft werden, weil Anthropic gerade nicht erreichbar ist. Bitte später erneut versuchen.',
    csrf: causes.csrf
  };
  class PageInput extends Error {}
  const explain = (error, otherwise) => error instanceof PageInput ? error.message
    : Object.hasOwn(pageErrors, error.code) ? pageErrors[error.code] + (error.code.startsWith('api_key') ? ' Es wurde nichts geändert.' : '') : otherwise;
  async function pageRequest(area, method = 'GET', csrf = '', body = null) {
    const headers = new Headers({'Accept': 'application/json'});
    if (method !== 'GET') headers.set('X-CSRFToken', csrf);
    if (body) headers.set('Content-Type', 'application/json');
    const response = await originalFetch('/privacy-bridge/' + area, {method, credentials: 'same-origin', cache: 'no-store', headers, ...(body ? {body: JSON.stringify(body)} : {})});
    let value = {}; try { value = await response.json(); } catch (_) {}
    if (!response.ok) { const error = new Error('page'); error.code = value?.privacy_stage; error.spots = value?.spots; throw error; }
    return value;
  }
  const lines = (value) => value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const count = (number, one, many) => `${number} ${number === 1 ? one : many}`;
  const labelled = (id, text, element, help) => {
    const field = node('div', undefined, 'privacy-bridge-field'), label = node('label', text);
    element.id = 'privacy-bridge-' + id; label.htmlFor = element.id;
    field.append(label, element);
    if (help) { const note = node('p', help, 'privacy-bridge-note'); note.id = element.id + '-help'; element.setAttribute('aria-describedby', note.id); field.append(note); }
    return field;
  };
  const checkbox = (id, text, checked) => {
    const label = node('label', undefined, 'privacy-bridge-check'), box = node('input', undefined, 'form-check-input');
    box.type = 'checkbox'; box.checked = checked; box.id = 'privacy-bridge-' + id;
    label.append(box, node('span', text)); return {label, box};
  };
  const area = (value, rows) => {
    const element = node('textarea', undefined, 'form-control');
    element.value = value.join('\n'); element.rows = rows; element.spellcheck = false; element.autocomplete = 'off';
    return element;
  };
  const plainConnection = (what) => location.protocol === 'https:' ? [] : [node('p', `Diese Seite nutzt kein HTTPS: ${what} unverschlüsselt durch dein Netz. Nur im eigenen, vertrauenswürdigen Netz bearbeiten.`, 'privacy-bridge-note privacy-bridge-warning')];

  // Prices per token compared with Haiku; the larger models also think first.
  const modelNotes = {
    'claude-haiku-5-5': [' (schnell und günstig)', 'Reicht für die meisten Dokumente.'],
    'claude-sonnet-5-6': [' (gründlicher)', 'Der Preis je Textmenge ist etwa 20-mal so hoch wie bei Haiku. Denkt vor der Antwort nach, das dauert länger und kostet zusätzlich.'],
    'claude-opus-5-6': [' (am gründlichsten)', 'Der Preis je Textmenge ist etwa 40-mal so hoch wie bei Haiku. Denkt vor der Antwort nach, das dauert länger und kostet zusätzlich. Anthropic verlangt für dieses Modell, dass Anfragen 30 Tage gespeichert werden.']
  };
  // Each row shows its state in one line. The form is loaded when it is opened,
  // so private values reach the browser only when somebody wants to edit them.
  const pageRows = [
    {id: 'key', title: 'Anthropic-Schlüssel', edit: 'Ändern', save: 'Prüfen und speichern',
      state: ({key}) => key.source ? [`Hinterlegt, endet auf …${key.ending}${key.source === 'nas' ? ' (Datei auf dem Server)' : ''}`, true] : ['Noch nicht hinterlegt', false],
      build: async ({body, changed, extra, finish}) => {
        const data = await pageRequest('api-key'), input = node('input', undefined, 'form-control');
        input.type = 'password'; input.autocomplete = 'off'; input.spellcheck = false; input.maxLength = 600;
        input.setAttribute('data-1p-ignore', ''); input.setAttribute('data-lpignore', 'true');
        body.append(labelled('key-input', data.source ? 'Neuer Schlüssel (ersetzt den bisherigen)' : 'API-Schlüssel', input, 'Wird vor dem Speichern kostenlos bei Anthropic geprüft, ohne Dokumentdaten, und danach nicht mehr angezeigt.'), ...plainConnection('Der Schlüssel geht'));
        if (data.source === 'paperless') {
          const remove = button('Schlüssel entfernen', 'btn btn-outline-danger', 'privacy-bridge-key-remove'); let sure = false;
          remove.addEventListener('click', () => {
            if (!sure) { sure = true; remove.textContent = 'Wirklich entfernen'; return; }
            return finish(async () => { await pageRequest('api-key', 'DELETE', data.csrf_token); return 'Schlüssel entfernt.'; });
          });
          extra.append(remove);
        }
        return async () => {
          const key = input.value.trim(); if (!key) throw new PageInput('Bitte einen Schlüssel eintragen.');
          const saved = await pageRequest('api-key', 'POST', data.csrf_token, {key});
          return saved.result === 'unchecked' ? 'Gespeichert, aber nicht geprüft: Die Verbindung zu Claude ist auf dem Server ausgeschaltet.' : 'Geprüft und gespeichert.';
        };
      }},
    {id: 'people', title: 'Personen', edit: 'Bearbeiten',
      state: ({status}) => status.profile ? [`${count(status.people, 'Person', 'Personen')}, vollständig geprüft`, true] : ['Noch nicht vollständig, Vorschläge sind gesperrt', false],
      build: async ({body, changed}) => {
        const data = await pageRequest('profile'), forms = [], categories = Object.entries(data.categories);
        const list = node('div', undefined, 'privacy-bridge-people'), add = button('Person hinzufügen', 'btn btn-outline-secondary', 'privacy-bridge-add-person');
        const refresh = () => { add.disabled = forms.length >= 6; for (const form of forms) form.remove.hidden = forms.length < 2; };
        let number = 0;
        const append = (person, open) => {
          const prefix = `person-${++number}`, box = node('details', undefined, 'privacy-bridge-person'), heading = node('summary');
          box.id = 'privacy-bridge-' + prefix; box.open = open;
          const groups = {}, grid = node('div', undefined, 'privacy-bridge-grid');
          for (const [category, label] of categories) { groups[category] = area(person.groups[category] || [], 2); grid.append(labelled(`${prefix}-${category}`, label, groups[category])); }
          const more = area(person.legacy_values || [], 2);
          if (person.legacy_values?.length) grid.append(labelled(prefix + '-more', 'Weitere Angaben', more));
          const before = person.reviewed_categories, complete = categories.every(([category]) => before.includes(category));
          const check = checkbox(prefix + '-reviewed', 'Ich habe alle Felder geprüft. Leere Felder sind absichtlich leer.', complete);
          const remove = button('Person entfernen', 'btn btn-sm btn-outline-danger', `privacy-bridge-${prefix}-remove`);
          const all = () => [...Object.values(groups), more].flatMap(element => lines(element.value));
          const describe = () => { heading.textContent = `${lines(groups.names?.value || '')[0] || 'Neue Person'} · ${count(all().length, 'Angabe', 'Angaben')}${check.box.checked ? '' : ' · noch nicht geprüft'}`; };
          const form = {remove, filled: () => all().length > 0, checked: () => check.box.checked, box, value: () => ({id: person.id,
            groups: Object.fromEntries(Object.entries(groups).map(([key, element]) => [key, lines(element.value)])), legacy_values: lines(more.value),
            // An unchanged partly reviewed profile keeps its individual marks.
            reviewed_categories: check.box.checked ? categories.map(([category]) => category) : complete ? [] : before})};
          for (const name of ['input', 'change']) box.addEventListener(name, describe);
          remove.addEventListener('click', () => { forms.splice(forms.indexOf(form), 1); box.remove(); refresh(); changed(); });
          box.append(heading, grid, check.label, remove); forms.push(form); list.append(box); describe(); refresh();
        };
        data.people.forEach(person => append(person, data.people.length === 1));
        add.addEventListener('click', () => {
          const used = new Set(forms.map(form => form.value().id)); let free = 1; while (used.has('person-' + free)) free++;
          append({id: 'person-' + free, groups: {}, reviewed_categories: []}, true); changed();
        });
        body.append(node('p', 'Diese Angaben werden in jedem Text durch [PRIVATE] ersetzt. Eine Angabe pro Zeile, verschiedene Schreibweisen einzeln.'), list, add, ...plainConnection('Die Angaben gehen'));
        return async () => {
          const saved = await pageRequest('profile', 'POST', data.csrf_token, {people: forms.map(form => form.value()), revision: data.revision});
          return saved.complete ? 'Gespeichert. Noch offene Vorschläge müssen neu begonnen werden.' : 'Gespeichert. Es fehlen noch Angaben oder die Bestätigung bei einer Person.';
        };
      }},
    {id: 'rules', title: 'Immer maskieren', edit: 'Bearbeiten',
      state: ({status}) => [status.rules ? `${count(status.rules, 'zusätzlicher Begriff', 'zusätzliche Begriffe')}` : 'Keine zusätzlichen Begriffe', null],
      build: async ({body}) => {
        const data = await pageRequest('rules'), values = area(data.values, 8);
        body.append(labelled('rules', 'Begriffe, einer pro Zeile', values, 'Höchstens 200. Absender nur eintragen, wenn sie nicht mehr als Korrespondent vorgeschlagen werden sollen.'), ...plainConnection('Die Begriffe gehen'));
        return async () => {
          const wanted = lines(values.value);
          if (wanted.length > 200) throw new PageInput('Höchstens 200 Begriffe sind möglich.');
          if (wanted.some(line => line.length < 2 || line.length > 500 || /\[private\]/i.test(line))) throw new PageInput('Jeder Begriff braucht 2 bis 500 Zeichen und darf nicht [PRIVATE] enthalten.');
          await pageRequest('rules', 'POST', data.csrf_token, {values: wanted, revision: data.revision});
          return 'Gespeichert. Gilt für jede künftige Prüfung.';
        };
      }},
    {id: 'model', title: 'Modell und Prompt', edit: 'Ändern',
      state: ({value, models}) => [`${models.find(model => model.id === value.model)?.name || value.model}, ${value.instructions === null ? 'Standard-Prompt' : 'eigener Prompt'}`, null],
      build: async ({body, extra, changed}) => {
        const data = await pageRequest('settings'), {value, prompt} = data, model = node('select', undefined, 'form-select');
        for (const entry of data.models) { const option = node('option', entry.name + (modelNotes[entry.id]?.[0] || '')); option.value = entry.id; model.append(option); }
        model.value = value.model;
        const field = labelled('model', 'Modell', model, ' '), note = field.children[2];
        const describe = () => { note.textContent = modelNotes[model.value]?.[1] || ''; };
        model.addEventListener('change', describe); describe();
        const text = area([value.instructions ?? prompt.default], 9); text.maxLength = prompt.max; text.spellcheck = true;
        const fixed = node('details', undefined, 'privacy-bridge-more');
        fixed.append(node('summary', 'Was wird immer zusätzlich gesendet?'), node('p', 'Diese Vorgabe schützt vor Anweisungen, die in einem Dokument stehen, und hält die Antwort lesbar. Sie ist nicht änderbar:'), node('p', prompt.fixed));
        body.append(field, labelled('prompt', 'Prompt', text, 'Sagt Claude, wie Titel, Tags, Dokumenttyp, Korrespondent und Datum aussehen sollen. Geht bei jeder Anfrage mit, deshalb keine persönlichen Angaben eintragen. Der Absender wird immer aus dem Titel entfernt.'), fixed);
        const standard = button('Standard-Prompt einsetzen', 'btn btn-outline-secondary', 'privacy-bridge-prompt-default');
        standard.addEventListener('click', () => { text.value = prompt.default; changed(); });
        extra.append(standard);
        return async () => {
          const own = text.value.normalize('NFKC').replace(/\u00ad/g, '').replace(/\r\n?/g, '\n').replace(/\t/g, ' ').trim();
          if (!own) throw new PageInput('Der Prompt darf nicht leer sein. Mit „Standard-Prompt einsetzen“ holst du die Vorgabe zurück.');
          if (own.length > prompt.max) throw new PageInput(`Der Prompt darf höchstens ${prompt.max} Zeichen lang sein.`);
          try { await pageRequest('settings', 'POST', data.csrf_token, {value: {...value, model: model.value, instructions: own === prompt.default ? null : own}}); }
          catch (error) {
            // Only what the user has just typed is repeated, never a server text.
            const spots = error.code === 'instructions_private' && Array.isArray(error.spots) ? error.spots.filter(spot => typeof spot === 'string' && spot && own.includes(spot)) : [];
            if (!spots.length) throw error;
            throw new PageInput(`Diese Stellen gelten als private Angaben: ${spots.map(spot => `„${spot}“`).join(', ')}. Bitte ändern oder entfernen, der Prompt geht bei jeder Anfrage mit. Es wurde nichts gespeichert.`);
          }
          return 'Gespeichert. Gilt ab der nächsten Anfrage.';
        };
      }},
    {id: 'sending', title: 'Senden an Claude', edit: 'Ändern',
      state: ({value, status}) => [`${status.calls} von ${value.daily_limit} Anfragen in 24 Stunden, Rückfrage bei gelben Hinweisen ${value.confirm_hints ? 'an' : 'aus'}`, status.calls < value.daily_limit ? null : false],
      build: async ({body}) => {
        const data = await pageRequest('settings'), limit = node('input', undefined, 'form-control');
        limit.type = 'number'; limit.min = 1; limit.max = 1000; limit.value = String(data.value.daily_limit);
        const hints = checkbox('confirm-hints', 'Nachfragen, wenn beim Senden noch gelbe Hinweise offen sind', data.value.confirm_hints);
        body.append(labelled('daily-limit', 'Höchstens so viele Anfragen in 24 Stunden', limit, 'Schützt vor unerwarteten Kosten. 1 bis 1000.'), hints.label);
        return async () => {
          const daily_limit = Number(limit.value);
          if (!Number.isInteger(daily_limit) || daily_limit < 1 || daily_limit > 1000) throw new PageInput('Bitte eine Zahl von 1 bis 1000 eintragen.');
          await pageRequest('settings', 'POST', data.csrf_token, {value: {...data.value, daily_limit, confirm_hints: hints.box.checked}});
          return 'Gespeichert.';
        };
      }},
    {id: 'inbox', title: 'Neue Dokumente vorbereiten', edit: 'Ändern',
      state: ({value, tags}) => [value.inbox_tag ? `Automatisch bei Tag „${tags.find(tag => tag.id === value.inbox_tag)?.name || `nicht mehr vorhanden, ID ${value.inbox_tag}`}“` : 'Nur, wenn du „Vorschlagen“ wählst', null],
      build: async ({body}) => {
        const data = await pageRequest('settings'), {value} = data, tag = node('select', undefined, 'form-select');
        const known = data.tags.some(entry => entry.id === value.inbox_tag);
        for (const [id, name] of [['', 'Kein Tag'], ...(value.inbox_tag && !known ? [[value.inbox_tag, `Nicht mehr vorhanden (ID ${value.inbox_tag})`]] : []), ...data.tags.map(entry => [entry.id, entry.name])]) {
          const option = node('option', name); option.value = String(id); tag.append(option);
        }
        tag.value = value.inbox_tag ? String(value.inbox_tag) : '';
        body.append(labelled('inbox-tag', 'Eingangs-Tag', tag, 'Neue Dokumente mit diesem Tag werden vorab auf dem Server gelesen und maskiert. Gesendet wird erst nach deiner Freigabe. Das Tag bleibt beim Übernehmen von Vorschlägen erhalten.'));
        return async () => {
          await pageRequest('settings', 'POST', data.csrf_token, {value: {...value, inbox_tag: tag.value ? Number(tag.value) : null}});
          return 'Gespeichert.';
        };
      }}
  ];
  function createPage() {
    const page = node('section', undefined, 'privacy-bridge-page'); page.id = PAGE; page.setAttribute('aria-labelledby', 'privacy-bridge-page-heading');
    const heading = node('h3', 'Privacy Bridge'); heading.id = 'privacy-bridge-page-heading'; heading.tabIndex = -1;
    const overall = node('p', 'Wird geladen …', 'privacy-bridge-overall'); overall.id = 'privacy-bridge-overall'; overall.setAttribute('role', 'status');
    const list = node('div', undefined, 'privacy-bridge-rows'); list.hidden = true;
    page.append(heading, node('p', 'Einstellungen für Dokumentvorschläge mit Claude', 'privacy-bridge-note'), overall, list);
    const rows = pageRows.map(definition => createRow(definition, load));
    list.append(...rows.map(row => row.element));
    async function load() {
      try {
        const [settings, key] = await Promise.all([pageRequest('settings'), pageRequest('api-key')]), data = {...settings, key};
        for (const row of rows) row.show(data);
        const {cloud, write, profile} = data.status;
        const missing = [!key.source && 'Schlüssel hinterlegen', !profile && 'Personen vollständig prüfen'].filter(Boolean);
        const off = [!cloud && 'Die Verbindung zu Claude', !write && 'Das Speichern in Paperless'].filter(Boolean);
        overall.dataset.tone = missing.length || off.length ? 'open' : 'ready';
        overall.textContent = missing.length ? `Noch zu tun: ${missing.join(' und ')}.`
          : off.length ? `${off.join(' und ')} ist in der Serverkonfiguration ausgeschaltet.` : 'Alles eingerichtet. Vorschläge sind möglich.';
        list.hidden = false;
      } catch (error) {
        overall.dataset.tone = 'open'; overall.textContent = explain(error, 'Die Einstellungen sind gerade nicht erreichbar. Bitte die Seite neu laden.');
      }
    }
    load(); return page;
  }
  function createRow({id, title, edit, save: action = 'Speichern', state, build}, reload) {
    const element = node('section', undefined, 'privacy-bridge-row'), head = node('div', undefined, 'privacy-bridge-row-head'), text = node('div');
    const heading = node('h4', title), summary = node('p'), message = node('p', '', 'privacy-bridge-status');
    heading.id = `privacy-bridge-${id}-heading`; summary.id = `privacy-bridge-${id}-summary`; message.id = `privacy-bridge-${id}-status`; message.setAttribute('role', 'status');
    const open = button(edit, 'btn btn-outline-secondary', `privacy-bridge-${id}-edit`), form = node('form', undefined, 'privacy-bridge-row-form');
    open.setAttribute('aria-describedby', heading.id); open.setAttribute('aria-expanded', 'false');
    form.id = `privacy-bridge-${id}-form`; form.hidden = true; form.autocomplete = 'off'; form.noValidate = true; open.setAttribute('aria-controls', form.id);
    text.append(heading, summary); head.append(text, open); element.append(head, form, message);
    const say = (value, tone = '') => { message.textContent = value; message.dataset.tone = tone; };
    const close = () => { form.hidden = true; form.replaceChildren(); unsaved.delete(id); open.hidden = false; open.setAttribute('aria-expanded', 'false'); open.focus(); };
    let busy = false;
    const finish = async (step) => {
      if (busy) return;
      busy = true; form.inert = true; say('Wird gespeichert …', 'busy');
      try { const done = await step(); await reload(); close(); say(done, 'success'); }
      catch (error) { say(explain(error, 'Der Vorgang wurde nicht bestätigt. Bitte die Seite neu laden und den angezeigten Stand prüfen.'), 'error'); }
      finally { busy = false; form.inert = false; }
    };
    open.addEventListener('click', async () => {
      if (busy) return;
      busy = true; open.disabled = true; say('Wird geladen …', 'busy');
      const body = node('div', undefined, 'privacy-bridge-row-body'), extra = node('div', undefined, 'privacy-bridge-row-extra');
      const save = button(action, 'btn btn-primary', `privacy-bridge-${id}-save`), cancel = button('Abbrechen', 'btn btn-outline-secondary', `privacy-bridge-${id}-cancel`);
      const changed = () => { save.disabled = false; unsaved.add(id); if (!busy) say(''); };
      save.type = 'submit'; save.disabled = true;
      try {
        const store = await build({body, extra, changed, finish}), controls = node('div', undefined, 'privacy-bridge-row-controls');
        for (const name of ['input', 'change']) body.addEventListener(name, changed);
        form.onsubmit = (event) => { event.preventDefault(); if (!save.disabled) return finish(store); };
        cancel.addEventListener('click', () => { if (!busy) { close(); say(''); } });
        controls.append(save, cancel, extra); form.replaceChildren(body, controls);
        form.hidden = false; open.hidden = true; open.setAttribute('aria-expanded', 'true'); say('');
        body.querySelector?.('input, textarea, select, summary')?.focus();
      } catch (error) { say(explain(error, 'Gerade nicht erreichbar. Bitte später erneut versuchen.'), 'error'); }
      finally { busy = false; open.disabled = false; }
    });
    return {element, show: (data) => { const [value, good] = state(data); summary.textContent = value; summary.dataset.good = String(good); }};
  }
  // Leaving with open edits needs a decision, both inside and outside Paperless.
  document.addEventListener('click', (event) => {
    const link = event.target instanceof Element ? event.target.closest('a[href]') : null;
    if (!link || !unsaved.size || !onPage() || link.target === '_blank' || link.closest('#' + PAGE)) return;
    if (window.confirm('Deine Änderungen an der Privacy Bridge sind noch nicht gespeichert. Seite trotzdem verlassen?')) { unsaved = new Set(); return; }
    event.preventDefault(); event.stopImmediatePropagation();
  }, true);
  window.addEventListener('beforeunload', (event) => { if (unsaved.size && onPage()) event.preventDefault(); });
  const renderBridge = () => { configurationNotice(); sidebarEntry(); renderPage(); };
  for (const name of ['hashchange', 'popstate']) window.addEventListener(name, renderBridge);
  // Angular changes the address without an event, sometimes without redrawing.
  for (const name of ['pushState', 'replaceState']) {
    const change = window.history?.[name]; if (!change) continue;
    window.history[name] = function(...values) { const result = change.apply(this, values); queueMicrotask(renderBridge); return result; };
  }
  document.addEventListener('DOMContentLoaded', () => {
    renderBridge();
    renderCorrespondent();
    // Paperless changes the page in bursts; one check per frame is enough.
    let queued=false;
    new MutationObserver(()=>{
      if(queued)return;queued=true;
      requestAnimationFrame(()=>{queued=false;renderBridge();renderCorrespondent();});
    }).observe(document.body, {childList: true, subtree: true});
  }, {once: true});
})();
