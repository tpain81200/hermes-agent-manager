// Full-window "Drop to attach" overlay. Only drags that carry Files show it; the drop is handed to the
// composer of the open chat (Hermes or Claude Code) through the same attach() path as the paperclip button.
import { el, icon, toast } from './util.js';

let target = null;           // { comp: HTMLElement, attach(file), accepts?(file), label?, rejectMsg? }
let overlay = null;
let depth = 0;
// Without its own `accepts`, a target takes images only (the Claude Code composer).
const IMAGES_LABEL = 'Images: PNG, JPEG, GIF, WebP';
const isImage = (f) => f.type.startsWith('image/');

/** A chat view calls this once its composer is built; returns a function that unregisters it. */
export function registerDropTarget(t) {
  target = t;
  return () => { if (target === t) target = null; };
}

const hasFiles = (e) => !!e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
const activeTarget = () => (target && target.comp?.isConnected ? target : null);

function show() {
  if (!overlay) {
    overlay = el('div', { class: 'drop-overlay', 'aria-hidden': 'true' },
      el('div', { class: 'drop-box' }, icon('clip', 'icon drop-icon'), el('div', { class: 'drop-title', text: 'Drop to attach' }), el('div', { class: 'drop-sub', text: IMAGES_LABEL })));
    document.body.append(overlay);
  }
  const t = activeTarget();
  overlay.querySelector('.drop-sub').textContent = t ? (t.label || IMAGES_LABEL) : 'Open a chat to attach files';
  overlay.classList.add('on');
}
function hide() { depth = 0; overlay?.classList.remove('on'); }

export function installDropzone() {
  if (installDropzone.done) return; installDropzone.done = true;
  window.addEventListener('dragenter', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault(); depth++; show();
  });
  window.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;           // text/link drags keep native behaviour
    e.preventDefault();
    e.dataTransfer.dropEffect = activeTarget() ? 'copy' : 'none';
    if (!overlay?.classList.contains('on')) { depth = Math.max(depth, 1); show(); }
  });
  window.addEventListener('dragleave', (e) => {
    if (!hasFiles(e)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0 || (e.relatedTarget === null && e.clientX <= 0 && e.clientY <= 0)) hide();
  });
  window.addEventListener('drop', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();                 // never let the browser open/navigate to the file
    hide();
    const files = [...(e.dataTransfer.files || [])];
    const t = activeTarget();
    if (!t) { toast('Open a chat to attach files'); return; }
    const accepts = t.accepts || isImage;
    const ok = files.filter(f => accepts(f));
    if (!ok.length) { toast(t.rejectMsg || 'Only images can be attached (PNG, JPEG, GIF, WebP)', 'err'); return; }
    const skipped = files.length - ok.length;
    if (skipped) toast(`Skipped ${skipped} ${t.accepts ? 'unsupported' : 'non-image'} file${skipped > 1 ? 's' : ''}`, 'err');
    ok.forEach(f => t.attach(f));
    t.comp.querySelector('textarea')?.focus();
  });
  window.addEventListener('dragend', hide);
  window.addEventListener('blur', hide);
}
