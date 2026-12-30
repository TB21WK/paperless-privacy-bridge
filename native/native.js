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
    technical_access: 'Dem technischen Nutzer „paperless-ai“ fehlt das Recht, dieses Dokument anzuzeigen oder zu bearbeiten.',
    api_key_missing: 'Es ist kein Anthropic-Schlüssel hinterlegt. Ein Administrator kann ihn in der Paperless-Konfiguration eintragen.',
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
    review_outdated: ['Vorschlag veraltet', 'Das Dokument oder das Datenschutzprofil wurde geändert, seit Claude den Vorschlag erstellt hat. Er wird deshalb nicht mehr angeboten.', 'Neu beginnen'],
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
      throw new PrivacyStepError(stage,response.status,code);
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
        lead.append(node('strong', 'Nur dieser Text'), ' geht nach deinem Klick kostenpflichtig an Claude Haiku 5.5. Entferne vorher alle persönlichen Angaben.');
        const more = node('details', undefined, 'privacy-bridge-more');
        more.append(node('summary', 'Was wird übertragen?'),
          node('p', 'Übertragen wird ausschließlich der unten sichtbare Text von Seite 1. Nicht übertragen werden Dateien, der Originaltitel, weitere Seiten und RAG-Beispiele. Du kannst Text löschen oder durch [PRIVATE] ersetzen, aber nichts ergänzen.'),
          node('p', 'Der Absender muss lesbar bleiben, wenn er als Korrespondent vorgeschlagen werden soll.'));
        header.append(lead, more);

        const tools = node('div', undefined, 'privacy-bridge-tools');
        tools.setAttribute('role', 'group'); tools.setAttribute('aria-label', 'Text bearbeiten');
        const mask = button('Maskieren', 'btn btn-sm btn-primary', 'privacy-bridge-mask');
        const remember = button('Künftig immer maskieren', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-remember');
        const reset = button('Zurücksetzen', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-reset');
        const next = button('Nächster Hinweis', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-next');
        const canRemember = Boolean(prepared.can_remember_exclusions && actions.remember);
        tools.append(mask); if (canRemember) tools.append(remember);
        const maskHints = button('Alle Hinweise maskieren', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-mask-hints');
        tools.append(next, maskHints, reset);
        const help = node('p', undefined, 'privacy-bridge-help');
        help.id = 'privacy-bridge-help';

        // Colour names are written out, so the legend also works without colour.
        const legend = node('ul', undefined, 'privacy-bridge-legend');
        legend.id = 'privacy-bridge-legend'; legend.setAttribute('aria-label', 'Bedeutung der Farben');
        for (const [name, cls, meaning] of [
          ['Grün', 'privacy-bridge-masked', 'maskiert, Claude sieht nur [PRIVATE]'],
          ['Gelb', 'privacy-bridge-hint', 'vielleicht persönlich, wird noch mitgesendet'],
          ['Rot umrandet', 'privacy-bridge-hint privacy-bridge-current', 'gerade ausgewählter Hinweis'],
          ['Ohne Farbe', 'privacy-bridge-plain', 'wird so gesendet, bitte selbst prüfen']
        ]) {
          const entry = node('li');
          entry.append(node('span', name, cls), ' ' + meaning);
          legend.append(entry);
        }

        const label = node('label', 'Seite 1 · Text für Claude', 'privacy-bridge-label');
        label.htmlFor = 'privacy-bridge-text';
        const editor = node('div', undefined, 'privacy-bridge-editor');
        const mirror = node('div', undefined, 'privacy-bridge-mirror'); mirror.setAttribute('aria-hidden', 'true');
        const text = node('textarea');
        text.id = 'privacy-bridge-text'; text.value = prepared.text;
        text.spellcheck = false; text.autocomplete = 'off';
        text.setAttribute('autocapitalize', 'off');
        text.setAttribute('aria-describedby', 'privacy-bridge-help privacy-bridge-legend privacy-bridge-summary');
        editor.append(mirror, text);
        const summary = node('p', undefined, 'privacy-bridge-summary'); summary.id = 'privacy-bridge-summary';
        const expiry = node('div', undefined, 'privacy-bridge-expiry'); expiry.hidden = true;
        const expiryText = node('span');
        const renew = button('Prüfung erneuern', 'btn btn-sm btn-outline-secondary', 'privacy-bridge-renew');
        expiry.append(expiryText, renew);
        main.replaceChildren(tools, help, label, legend, editor, summary, expiry);
        controls.replaceChildren(cancel);
        const send = button('Geprüften Text senden', 'btn btn-primary', 'privacy-bridge-send');
        controls.append(send);

        // prepared.text can use CRLF, the textarea never does.
        let baseline = text.value, baselineTokens = wordTokens(baseline);
        let hints = [], current = null, busy = false, locked = false, expired = false, warned = false, announced = false;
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
        const refreshButtons = () => {
          const selected = selection(), frozen = busy || locked;
          mask.disabled = frozen || !maskable(selected);
          remember.disabled = frozen || expired || foreign !== null || !rememberable(selected);
          reset.disabled = frozen || text.value === baseline;
          next.disabled = maskHints.disabled = frozen || !hints.length;
          send.disabled = frozen || expired || foreign !== null || !text.value.trim() || text.value.length > MAX_TEXT;
          text.readOnly = frozen;
          const shown = selected && selected.value.replace(/\s+/g, ' ');
          help.textContent = maskable(selected)
            ? `Ausgewählt: „${shown.length > 60 ? shown.slice(0, 59) + '…' : shown}“`
            : canRemember ? 'Text markieren, dann maskieren: einmalig oder als lokale Regel für immer.' : 'Text markieren, dann maskieren.';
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
          current = null;
          summary.textContent = `${plural(marks.length, 'Stelle', 'Stellen')} maskiert · ${hints.length ? plural(hints.length, 'möglicher Hinweis', 'mögliche Hinweise') : 'keine automatischen Hinweise'} · ${value.length.toLocaleString('de-DE')} Zeichen. Hinweise sind unvollständig, bitte alles lesen.`;
          text.setAttribute('aria-invalid', String(foreign !== null));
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
          text.focus(); text.setSelectionRange(start, end);
          const quick = Math.max(end - start, value.length) <= 8000;
          if (!quick || !document.execCommand?.(value ? 'insertText' : 'delete', false, value)) text.setRangeText(value, start, end, 'end');
        };
        const select = (hint) => {
          if (current?.element) current.element.className = 'privacy-bridge-hint';
          current = hint; hint.element.className = 'privacy-bridge-hint privacy-bridge-current';
          text.setSelectionRange(hint.start, hint.end);
          editor.scrollTop = hint.element.offsetTop - editor.clientHeight / 2;
          refreshButtons();
        };
        next.addEventListener('click', () => {
          if (next.disabled) return;
          const following = hints.find(hint => hint.start >= (current ? current.end : text.selectionEnd)) || hints[0];
          select(following);
          say(`Hinweis ${hints.indexOf(following) + 1} von ${hints.length}: „${text.value.slice(following.start, following.end)}“`);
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
          if (following) { select(following); mask.focus(); }
          const message = problem();
          say(message || `${plural(spots.length, 'Stelle', 'Stellen')} maskiert.${following ? ' Nächster Hinweis ist ausgewählt.' : ''}`, message ? 'error' : 'success');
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
          text.setSelectionRange(0, 0); editor.scrollTop = 0; refreshButtons(); text.focus();
          const message = problem();
          say(message || `${plural(count, 'Hinweis', 'Hinweise')} maskiert. Bitte trotzdem den ganzen Text lesen; auch der Absender kann betroffen sein.`, message ? 'error' : 'success');
        });
        reset.addEventListener('click', () => {
          if (reset.disabled) return;
          insert(0, text.value.length, baseline); edited();
          text.setSelectionRange(0, 0); editor.scrollTop = 0; refreshButtons();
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
            locked = false; busy = false; replaceText(result.text); tick(); text.focus();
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
            deadline = fresh.deadline; expired = false; announced = false; locked = false;
            const same = fresh.text.replace(/\r\n?/g, '\n') === old;
            if (restore || !same) replaceText(fresh.text);
            say(restore || !same ? 'Der Text wurde neu geladen. Bitte vollständig erneut prüfen.' : 'Prüfung erneuert. Deine Änderungen sind erhalten.', 'success');
          } catch (error) {
            if (!closed) say(stepError(error).message, 'error');
          } finally {
            busy = false; renew.disabled = false;
            if (!closed) { tick(); refreshButtons(); if (expiry.hidden) text.focus(); }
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
        const interval = setInterval(tick, 1000); cleanups.push(() => clearInterval(interval));
        text.addEventListener('input', edited);
        const selectionChanged = () => { if (phase === 'review') refreshButtons(); };
        for (const name of ['select', 'keyup', 'mouseup']) text.addEventListener(name, selectionChanged);
        listen(document, 'selectionchange', selectionChanged); // Touch selection handles.
        onEscape = () => {
          if (phase !== 'review' || warned || text.value === baseline) return true;
          warned = true; say('Deine Änderungen gehen verloren. Zum Schließen erneut Esc drücken.', 'error'); return false;
        };
        send.addEventListener('click', () => {
          tick();
          if (send.disabled || phase !== 'review') return;
          if (currentDocument() !== id) { dismiss(); return; }
          phase = 'sending'; clearInterval(interval);
          busy = true; refreshButtons(); renew.disabled = true; expiry.hidden = true;
          cancel.textContent = 'Ausblenden';
          say('Text wird an Claude gesendet. Das kann einige Sekunden dauern …', 'busy'); cancel.focus();
          resolve(text.value);
        });
        render(); say(''); show(); text.focus(); text.setSelectionRange(0, 0); editor.scrollTop = 0; tick();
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
        const text = await view.review(prepared, {prepare, deadline,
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
  function configurationNotice() {
    if (location.pathname !== '/config') return;
    if (document.getElementById('privacy-bridge-configuration-note')) return;
    const heading = document.querySelector('h3');
    if (!heading) return;
    const note = node('div', 'Datenschutz-Erweiterung: Dokumentvorschläge kommen von Claude über die lokale Privacy Bridge mit Textfreigabe. Die unten eingestellte KI von Paperless ist nur für Chat und Suchindex zuständig und kann ausgeschaltet bleiben. Automatische Dokumentvorschläge sind in diesem Modus ausgeschaltet.', 'alert alert-info');
    note.id = 'privacy-bridge-configuration-note'; heading.after(note, keyPanel());
  }
  const keyErrors = {
    api_key_format: 'Das ist kein gültiger API-Schlüssel. Er beginnt mit „sk-ant-“; Admin-Schlüssel funktionieren hier nicht.',
    api_key_rejected: 'Anthropic hat den Schlüssel abgelehnt. Er ist falsch, abgelaufen, deaktiviert oder ohne Berechtigung.',
    api_key_workspace: 'Der Schlüssel gilt für die ganze Organisation. Bitte in der Claude Console einen Schlüssel für genau einen Arbeitsbereich anlegen.',
    api_key_model: 'Der Schlüssel hat keinen Zugriff auf Claude Haiku 5.5.',
    api_key_unavailable: 'Der Schlüssel konnte nicht geprüft werden, weil Anthropic gerade nicht erreichbar ist. Bitte später erneut versuchen.',
    csrf: causes.csrf
  };
  // Key maintenance for administrators. The stored key is never sent back.
  function keyPanel() {
    const path = '/privacy-bridge/api-key';
    const panel = node('section', undefined, 'privacy-bridge-key'); panel.id = 'privacy-bridge-api-key';
    panel.setAttribute('aria-labelledby', 'privacy-bridge-key-heading'); panel.hidden = true;
    const heading = node('h4', 'Anthropic-Schlüssel für Dokumentvorschläge'); heading.id = 'privacy-bridge-key-heading';
    const state = node('p'); state.id = 'privacy-bridge-key-state';
    const form = node('form'); form.autocomplete = 'off';
    const label = node('label', 'Neuer API-Schlüssel'); label.htmlFor = 'privacy-bridge-key-input';
    const input = node('input', undefined, 'form-control'); input.id = 'privacy-bridge-key-input';
    input.type = 'password'; input.autocomplete = 'off'; input.spellcheck = false; input.maxLength = 600;
    input.setAttribute('data-1p-ignore', ''); input.setAttribute('data-lpignore', 'true');
    input.setAttribute('aria-describedby', 'privacy-bridge-key-help privacy-bridge-key-status');
    const help = node('p', 'Der Schlüssel wird auf deinem NAS gespeichert und danach nicht mehr angezeigt. Vor dem Speichern wird er kostenlos bei Anthropic geprüft, ohne Dokumentdaten.', 'privacy-bridge-key-help');
    help.id = 'privacy-bridge-key-help';
    if (location.protocol !== 'https:') help.append(node('strong', ' Diese Seite nutzt kein HTTPS: Der Schlüssel wird unverschlüsselt zum NAS übertragen. Nur im eigenen, vertrauenswürdigen Netz speichern.'));
    const save = button('Prüfen und speichern', 'btn btn-primary', 'privacy-bridge-key-save'); save.type = 'submit'; save.disabled = true;
    const remove = button('Schlüssel entfernen', 'btn btn-outline-secondary', 'privacy-bridge-key-remove'); remove.hidden = true;
    const status = node('p', '', 'privacy-bridge-status'); status.id = 'privacy-bridge-key-status'; status.setAttribute('role', 'status');
    const row = node('div', undefined, 'privacy-bridge-tools'); row.append(save, remove);
    form.append(label, input, help, row, status); panel.append(heading, state, form);
    let csrf = '', busy = false, confirming = false;
    const say = (message, tone = '') => { status.textContent = message; status.dataset.tone = tone; };
    const refresh = () => { save.disabled = busy || !input.value.trim(); remove.disabled = input.disabled = busy; };
    const ask = () => { confirming = false; remove.textContent = 'Schlüssel entfernen'; };
    const show = (value) => {
      const ending = value.ending ? ` (endet auf …${value.ending})` : '';
      state.textContent = value.source === 'paperless' ? `Aktiv: hier gespeicherter Schlüssel${ending}.`
        : value.source === 'nas' ? `Aktiv: auf dem NAS hinterlegter Schlüssel${ending}. Ein hier gespeicherter Schlüssel hat Vorrang.`
        : 'Kein Schlüssel hinterlegt. Dokumentvorschläge sind bis dahin nicht möglich.';
      remove.hidden = value.source !== 'paperless';
      // The field is always empty; without this a stored key looks lost.
      label.textContent = value.source ? 'Schlüssel ersetzen (nur bei Bedarf)' : 'Neuer API-Schlüssel';
      input.placeholder = value.source ? `Gespeichert: ••••••••${value.ending || ''}` : '';
    };
    const call = async (method, body) => {
      const headers = new Headers({'Accept': 'application/json'});
      if (method !== 'GET') headers.set('X-CSRFToken', csrf);
      if (body) headers.set('Content-Type', 'application/json');
      const response = await originalFetch(path, {method, credentials: 'same-origin', cache: 'no-store', headers, ...(body ? {body: JSON.stringify(body)} : {})});
      let value = {}; try { value = await response.json(); } catch (_) {}
      if (!response.ok) { const error = new Error('api_key'); error.code = value?.privacy_stage; throw error; }
      return value;
    };
    const change = async (method, body, progress, done) => {
      if (busy) return;
      busy = true; refresh(); say(progress, 'busy');
      try { const value = await call(method, body); input.value = ''; show(value); say(done(value), 'success'); }
      catch (error) { say(`${Object.hasOwn(keyErrors, error.code) ? keyErrors[error.code] : 'Der Vorgang wurde nicht bestätigt. Bitte die Seite neu laden und den angezeigten Stand prüfen.'}${Object.hasOwn(keyErrors, error.code) ? ' Der bisherige Schlüssel bleibt unverändert.' : ''}`, 'error'); }
      finally { busy = false; ask(); refresh(); }
    };
    input.addEventListener('input', () => { ask(); refresh(); });
    form.addEventListener('submit', (event) => {
      event.preventDefault(); const key = input.value.trim();
      if (key) return change('POST', {key}, 'Schlüssel wird geprüft …', value => value.result === 'unchecked' ? 'Gespeichert, aber nicht geprüft: Der Cloud-Zugriff ist ausgeschaltet.' : 'Schlüssel geprüft und gespeichert. Er gilt ab sofort.');
    });
    remove.addEventListener('click', () => {
      if (!confirming) { confirming = true; remove.textContent = 'Wirklich entfernen'; say('Der hier gespeicherte Schlüssel wird gelöscht. Ein auf dem NAS hinterlegter Schlüssel gilt danach wieder. Zum Bestätigen erneut klicken.'); return; }
      return change('DELETE', null, 'Schlüssel wird entfernt …', () => 'Der hier gespeicherte Schlüssel wurde entfernt.');
    });
    // Stays hidden for everyone without administrator rights.
    call('GET').then(value => { csrf = value.csrf_token; show(value); panel.hidden = false; }).catch(error => {
      if (error.code === 'privacy_administrator' || error.code === 'paperless_permission') return;
      state.textContent = 'Die Schlüsselverwaltung ist gerade nicht erreichbar. Bitte die Seite neu laden.'; form.hidden = true; panel.hidden = false;
    });
    return panel;
  }
  document.addEventListener('DOMContentLoaded', () => {
    configurationNotice();
    renderCorrespondent();
    // Paperless changes the page in bursts; one check per frame is enough.
    let queued=false;
    new MutationObserver(()=>{
      if(queued)return;queued=true;
      requestAnimationFrame(()=>{queued=false;configurationNotice();renderCorrespondent();});
    }).observe(document.body, {childList: true, subtree: true});
  }, {once: true});
})();
