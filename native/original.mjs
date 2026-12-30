/* Shows PDF page 1 locally and finds the reviewed text on it. The page is only
   a second way to select: what Claude receives is always the text itself. */
const PDFJS = '/privacy-bridge/pdfjs-6.5.438/';
const MAX_PDF = 32_000_000;

// Letters and digits only: both PDF readers place spaces and hyphens differently.
function letters(value) {
  const chars = [], starts = [], ends = [];
  for (const match of value.matchAll(/\P{M}\p{M}*/gu)) {
    for (const char of match[0].normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '')) {
      for (let unit = 0; unit < char.length; unit++) { chars.push(char[unit]); starts.push(match.index); ends.push(match.index + match[0].length); }
    }
  }
  return {chars: chars.join(''), starts, ends};
}
const pieces = (text, pattern, from = 0) => [...text.matchAll(pattern)]
  .map(match => ({text: match[0], at: from + match.index, ...letters(match[0])})).filter(piece => piece.chars);

/* Every word gets one state: open (is sent, with its place in the text), masked
   (certainly not part of the text) or unsure. Masked is only claimed when no
   possible assignment covers the word. `missing` counts text without a place. */
export function locate(words, text) {
  let page = ''; const spans = [];
  for (const word of words) { const {chars} = letters(word); spans.push([page.length, page.length + chars.length]); page += chars; }
  const placed = [], missing = [];
  let position = 0;
  const place = (piece, level) => {
    const first = page.indexOf(piece.chars, position);
    if (first >= 0) { placed.push({...piece, first}); position = first + piece.chars.length; return; }
    if (level === 2) { missing.push(piece.chars); return; }
    for (const part of pieces(piece.text, level ? /\S+/g : /[^\n]+/g, piece.at)) place(part, level + 1);
  };
  // Placeholders become separators of the same length, so all offsets stay.
  for (const piece of pieces(text.replaceAll('[PRIVATE]', '\0'.repeat(9)), /[^\0]+/g)) place(piece, 0);
  const offset = new Array(page.length).fill(null); // null masked, -1 unsure, else [start, end]
  let limit = page.length;
  for (const piece of placed.toReversed()) {
    const size = piece.chars.length, last = page.lastIndexOf(piece.chars, limit - size);
    limit = last;
    if (last === piece.first) for (let i = 0; i < size; i++) offset[last + i] = [piece.at + piece.starts[i], piece.at + piece.ends[i]];
    else offset.fill(-1, piece.first, last + size);
  }
  return {missing: missing.length, words: spans.map(([from, to]) => {
    if (from === to) return {state: 'none'};
    const places = offset.slice(from, to), open = places.filter(Array.isArray), chars = page.slice(from, to);
    if (places.includes(-1)) return {state: 'unsure'};
    if (open.length) return {state: 'open', start: open[0][0], end: open.at(-1)[1]};
    return {state: missing.some(value => value.includes(chars) || chars.includes(value)) ? 'unsure' : 'masked'};
  })};
}

// Splits one run of text into words with boxes in shares of the page size.
function boxes(item, style, viewport, context) {
  const [a, b, c, d, e, f] = item.transform, [A, B, C, D, E, F] = viewport.transform;
  const move = (x, y) => [A * x + C * y, B * x + D * y];
  const [x, y] = [A * e + C * f + E, B * e + D * f + F], along = move(a, b), up = move(c, d);
  const length = Math.hypot(...along) || 1, height = Math.hypot(...up);
  if (!height || !item.width) return [];
  const step = along.map(value => value / length * item.width * viewport.scale);
  context.font = `100px ${style?.fontFamily || 'sans-serif'}`;
  const measure = text => context.measureText(text).width, total = measure(item.str) || 1;
  return [...item.str.matchAll(/\S+/g)].map(match => {
    const from = measure(item.str.slice(0, match.index)) / total, to = measure(item.str.slice(0, match.index + match[0].length)) / total;
    const xs = [], ys = [];
    for (const share of [from, to]) for (const rise of [-.22, .88]) { xs.push(x + step[0] * share + up[0] * rise); ys.push(y + step[1] * share + up[1] * rise); }
    const left = Math.min(...xs), top = Math.min(...ys);
    return {text: match[0], left: left / viewport.width, top: top / viewport.height,
      width: (Math.max(...xs) - left) / viewport.width, height: (Math.max(...ys) - top) / viewport.height};
  });
}

// The same file the Bridge reads, loaded with the rights of the signed-in user.
export async function openOriginal(id, headers, signal, load = fetch) {
  const [pdfjs, response] = await Promise.all([import(PDFJS + 'pdf.min.mjs'),
    load(`/api/documents/${id}/download/`, {credentials: 'same-origin', headers, cache: 'no-store', signal})]);
  if (!response.ok || !/^application\/pdf\b/i.test(response.headers.get('Content-Type') || '')) throw new Error('original_unavailable');
  const data = await response.arrayBuffer();
  if (data.byteLength > MAX_PDF) throw new Error('original_unavailable');
  pdfjs.GlobalWorkerOptions.workerSrc = PDFJS + 'pdf.worker.min.mjs';
  const task = pdfjs.getDocument({data, wasmUrl: PDFJS, enableXfa: false, verbosity: 0});
  try {
    const page = await (await task.promise).getPage(1), natural = page.getViewport({scale: 1});
    const viewport = page.getViewport({scale: Math.min(1600 / natural.width, 2600 / natural.height)});
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(viewport.width); canvas.height = Math.round(viewport.height);
    const content = await page.getTextContent(), context = canvas.getContext('2d'), words = [];
    for (const item of content.items) if (item.str?.trim()) words.push(...boxes(item, content.styles[item.fontName], viewport, context));
    await page.render({canvas, canvasContext: context, viewport}).promise;
    if (signal.aborted) throw new Error('original_unavailable');
    return {canvas, words};
  } finally { task.destroy(); }
}
