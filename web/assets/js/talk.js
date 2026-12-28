// "Talk": start a Live call with an agent from anywhere, in one tap. The call itself is live_call.js.
import { el, icon, toast, api, avatarFor } from './util.js';
import { state, go, refreshBoot, hermesUp } from './app.js';
import { liveCallSupported, liveCallActive, newAudioContext, livePrefs, face } from './live_call.js';
import { readyView, viewProblem } from './views/chats.js';

export const NEEDS_HTTPS = 'Live calls need the https:// address (or this computer itself) and a browser that can use the microphone.';

export function talkButton(profile, { small = false, label = 'Talk' } = {}) {
  const ok = liveCallSupported();
  const name = state.boot?.profiles?.find(p => p.id === profile)?.label || profile;
  const b = el('button', { class: `talk-btn ${small ? 'sm' : ''}`, type: 'button', 'aria-label': `Talk live with ${name}`, title: ok ? `Talk live with ${name}` : NEEDS_HTTPS, 'aria-disabled': ok ? null : 'true', 'data-talk': profile },
    icon('phone'), label);
  b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); talkTo(profile); });
  return b;
}

let starting = null;
export async function talkTo(profile) {
  if (starting || liveCallActive()) return;
  if (!liveCallSupported()) { toast(NEEDS_HTTPS, 'err'); return; }
  const label = state.boot?.profiles?.find(p => p.id === profile)?.label || profile;
  const ctx = newAudioContext(); ctx.resume(); // must happen inside the tap, or the browser keeps it silent
  let cancelled = false;
  const cancel = el('button', { class: 'lc-btn lc-end', type: 'button' }, icon('phoneOff'), el('span', { text: 'Cancel' }));
  const cover = el('div', { class: 'live-call', role: 'dialog', 'aria-modal': 'true', 'aria-label': `Calling ${label}`, 'data-state': 'thinking' },
    el('div', { class: 'lc-head' }, avatarFor(profile, label, 'sm'), el('strong', { text: label })),
    el('div', { class: 'lc-mid' }, el('div', { class: 'lc-orb' }, el('i'), el('b'), livePrefs.face ? face() : null), el('div', { class: 'lc-state', role: 'status', text: 'Connecting…' }), el('div', { class: 'lc-detail' })),
    el('div', { class: 'lc-foot' }, cancel));
  cancel.addEventListener('click', () => { cancelled = true; });
  document.body.append(cover); starting = cover;
  let call = null;
  try {
    const s = await api('/api/live/session', { body: { profile } });
    if (cancelled) return;
    if (s.created || !state.boot?.agents?.find(a => a.id === profile)) await refreshBoot();
    const main = state.boot?.agents?.find(a => a.id === profile)?.chat?.id;
    go(main === s.session_id ? `#/chats/${profile}` : `#/chats/${profile}/${encodeURIComponent(s.session_id)}`);
    const until = Date.now() + 20000;
    let view = null;
    while (!cancelled && !(view = readyView(profile, s.session_id))) {
      const problem = viewProblem();
      if (problem) throw new Error(problem);
      if (Date.now() > until) throw new Error(hermesUp(profile) ? 'the conversation did not open in time' : 'Hermes is not running on the server');
      await new Promise(r => setTimeout(r, 60));
    }
    if (!cancelled) { view.startCall(ctx); call = view.call; }
  } catch (e) {
    toast(`Could not start the call: ${e.message}`, 'err');
  } finally {
    cover.remove(); starting = null;
    if (!call) ctx.close().catch(() => {});
  }
}
