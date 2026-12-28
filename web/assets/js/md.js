// Minimal, safe Markdown -> DOM renderer.
// Never uses innerHTML: every piece of text becomes a text node, so raw HTML in messages is shown
// literally. Links are limited to http(s)/mailto and open in a new tab with noopener/noreferrer.
import { el, copyButton } from './util.js';

const SAFE_URL = /^(https?:\/\/|mailto:)/i;

export function renderMarkdown(src, opts = {}) {
  const root = el('div', { class: 'md' });
  if (!src) return root;
  const lines = String(src).replace(/\r\n?/g, '\n').split('\n');
  parseBlocks(lines, root, opts);
  return root;
}

function parseBlocks(lines, parent, opts) {
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    // fenced code
    const fence = line.match(/^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)?.*$/);
    if (fence) {
      const marker = fence[1];
      const lang = fence[2] || '';
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith(marker)) { buf.push(lines[i]); i++; }
      i++;
      parent.append(codeBlock(buf.join('\n'), lang));
      continue;
    }
    if (/^\s*$/.test(line)) { i++; continue; }
    // heading
    const h = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (h) {
      const level = Math.min(h[1].length, 4);
      const node = el('h' + level);
      inline(h[2], node);
      parent.append(node);
      i++;
      continue;
    }
    // hr
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { parent.append(el('hr')); i++; continue; }
    // blockquote
    if (/^\s{0,3}>/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s{0,3}>/.test(lines[i])) { buf.push(lines[i].replace(/^\s{0,3}>\s?/, '')); i++; }
      const bq = el('blockquote');
      parseBlocks(buf, bq, opts);
      parent.append(bq);
      continue;
    }
    // table
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(lines[i + 1])) {
      const header = splitRow(line);
      const aligns = splitRow(lines[i + 1]).map(c => c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : '');
      i += 2;
      const table = el('table');
      const thead = el('thead'); const tr = el('tr');
      header.forEach((c, k) => { const th = el('th', aligns[k] ? { style: { textAlign: aligns[k] } } : null); inline(c, th); tr.append(th); });
      thead.append(tr); table.append(thead);
      const tbody = el('tbody');
      while (i < lines.length && lines[i].includes('|') && !/^\s*$/.test(lines[i])) {
        const row = el('tr');
        splitRow(lines[i]).forEach((c, k) => { const td = el('td', aligns[k] ? { style: { textAlign: aligns[k] } } : null); inline(c, td); row.append(td); });
        tbody.append(row); i++;
      }
      table.append(tbody);
      parent.append(table);
      continue;
    }
    // list
    const lm = line.match(/^(\s*)([-*+]|\d{1,9}[.)])\s+/);
    if (lm) {
      i = parseList(lines, i, parent, opts);
      continue;
    }
    // paragraph
    const buf = [];
    while (i < lines.length && !/^\s*$/.test(lines[i]) && !/^\s{0,3}(#{1,6}\s|>|```|~~~)/.test(lines[i])
      && !/^(\s*)([-*+]|\d{1,9}[.)])\s+/.test(lines[i])) {
      buf.push(lines[i]); i++;
    }
    if (!buf.length) { buf.push(lines[i]); i++; }
    const p = el('p');
    buf.forEach((l, k) => {
      inline(l.replace(/\s+$/, ''), p);
      if (k < buf.length - 1) p.append(/ {2,}$|\\$/.test(l) ? el('br') : document.createTextNode('\n'));
    });
    p.style.whiteSpace = 'pre-line';
    parent.append(p);
  }
}

function parseList(lines, i, parent, opts) {
  const first = lines[i].match(/^(\s*)([-*+]|\d{1,9}[.)])\s+/);
  const indent = first[1].length;
  const ordered = /\d/.test(first[2]);
  const list = el(ordered ? 'ol' : 'ul');
  if (ordered) { const start = parseInt(first[2], 10); if (start !== 1) list.setAttribute('start', String(start)); }
  let li = null; let liLines = [];
  const flush = () => {
    if (!li) return;
    // first line inline, the rest as nested blocks (sub-lists etc.)
    const [head, ...rest] = liLines;
    const span = el('span'); inline(head, span); li.append(span);
    if (rest.length) {
      const sub = el('div');
      parseBlocks(rest.map(l => l.replace(new RegExp('^\\s{0,' + (indent + 4) + '}'), '')), sub, opts);
      li.append(...sub.childNodes);
    }
    list.append(li);
  };
  while (i < lines.length) {
    const line = lines[i];
    const m = line.match(/^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/);
    if (m && m[1].length <= indent + 1 && (/\d/.test(m[2]) === ordered)) {
      flush();
      li = el('li'); liLines = [m[3]];
      const task = m[3].match(/^\[( |x|X)\]\s+(.*)$/);
      if (task) { liLines = [(task[1] === ' ' ? '☐ ' : '☑ ') + task[2]]; }
      i++;
      continue;
    }
    if (/^\s*$/.test(line)) {
      // blank line: continue the list only if the next line is indented or another item
      const next = lines[i + 1];
      if (next !== undefined && (/^\s{2,}\S/.test(next) || /^(\s*)([-*+]|\d{1,9}[.)])\s+/.test(next))) { liLines.push(''); i++; continue; }
      break;
    }
    if (/^\s+\S/.test(line) && li) { liLines.push(line); i++; continue; }
    if (m && m[1].length > indent + 1 && li) { liLines.push(line); i++; continue; }
    if (li && !/^\s{0,3}(#{1,6}\s|>|```)/.test(line) && !m) { liLines[liLines.length - 1] += ' ' + line.trim(); i++; continue; }
    break;
  }
  flush();
  parent.append(list);
  return i;
}

function splitRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  return s.split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, '|'));
}

export function codeBlock(code, lang = '') {
  const wrap = el('div', { class: 'codeblock' });
  const head = el('div', { class: 'cb-head' }, el('span', { text: lang || 'text' }), copyButton(() => code));
  const pre = el('pre');
  const c = el('code');
  c.textContent = code;
  pre.append(c);
  wrap.append(head, pre);
  return wrap;
}

// Inline: code spans, bold, italics, strike, links, autolinks.
const INLINE_RE = /(`+)([\s\S]*?[^`])\1(?!`)|\*\*([^*]+?)\*\*|__([^_]+?)__|(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])|(?<![\w_])_(?!\s)([^_\n]+?)_(?![\w_])|~~([^~]+?)~~|!?\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)|(https?:\/\/[^\s<>()\]]+[^\s<>()\].,;:!?'"])/g;

export function inline(text, parent) {
  let last = 0;
  text = String(text);
  for (const m of text.matchAll(INLINE_RE)) {
    if (m.index > last) parent.append(document.createTextNode(unescape(text.slice(last, m.index))));
    if (m[1]) parent.append(el('code', { text: m[2].replace(/^ (.*) $/, '$1') }));
    else if (m[3] !== undefined || m[4] !== undefined) { const b = el('strong'); inline(m[3] ?? m[4], b); parent.append(b); }
    else if (m[5] !== undefined || m[6] !== undefined) { const e = el('em'); inline(m[5] ?? m[6], e); parent.append(e); }
    else if (m[7] !== undefined) { const s = el('del'); inline(m[7], s); parent.append(s); }
    else if (m[9] !== undefined) {
      const url = m[9];
      if (SAFE_URL.test(url)) {
        const a = el('a', { href: url, target: '_blank', rel: 'noopener noreferrer nofollow' });
        inline(m[8] || url, a);
        parent.append(a);
      } else {
        parent.append(document.createTextNode(m[0]));
      }
    } else if (m[10]) {
      parent.append(el('a', { href: m[10], target: '_blank', rel: 'noopener noreferrer nofollow', text: m[10] }));
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) parent.append(document.createTextNode(unescape(text.slice(last))));
  return parent;
}

function unescape(s) { return s.replace(/\\([\\`*_{}\[\]()#+\-.!|~>])/g, '$1'); }
