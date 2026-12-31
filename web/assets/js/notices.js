// "The agent is done" after a call: a toast while the page is on the screen, else a notification. With Web Push it also
// arrives when the browser is asleep or closed (server/push.py). Only this browser's own choice is kept here.
import { api, storage, popup, pictureOf } from './util.js';
import { on, go, state } from './app.js';

const supported = () => !!(window.isSecureContext && 'serviceWorker' in navigator && 'Notification' in window);
export const noticesWanted = () => storage.get('live.notify', true) !== false;
/** off, on, blocked (by the browser), ask (not decided yet), none (this browser cannot). */
export const noticeState = () => (!noticesWanted() ? 'off' : !supported() ? 'none' : { granted: 'on', denied: 'blocked' }[Notification.permission] || 'ask');

const bytes = (b64) => Uint8Array.from(atob(b64.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));

async function subscribe() {
  if (Notification.permission !== 'granted') return;
  try {
    const reg = await navigator.serviceWorker.ready;
    const { available, key } = await api('/api/push');
    if (!available || !reg.pushManager) return;
    let sub = await reg.pushManager.getSubscription();
    const same = sub && new Uint8Array(sub.options.applicationServerKey || []).join() === bytes(key).join();
    if (sub && !same) { await sub.unsubscribe(); sub = null; }
    sub ||= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(key) });
    await api('/api/push/subscribe', { body: { subscription: sub.toJSON() } });
  } catch { /* no push service here: it still works while the page is open */ }
}

/** Call inside a tap: browsers only ask for permission then. */
export async function askForNotices() {
  if (noticeState() !== 'ask') return noticeState();
  await Notification.requestPermission();
  subscribe();
  return noticeState();
}

export async function setNoticesWanted(yes) {
  storage.set('live.notify', !!yes);
  if (yes) { const s = await askForNotices(); if (s === 'on') await subscribe(); return s; }
  if (supported()) {
    const sub = await (await navigator.serviceWorker.getRegistration())?.pushManager?.getSubscription();
    if (sub) { await api('/api/push/unsubscribe', { body: { endpoint: sub.endpoint } }).catch(() => {}); await sub.unsubscribe().catch(() => {}); }
  }
  return 'off';
}

const hashOf = (n) => `#/chats/${n.profile}/${encodeURIComponent(n.session_id)}`;

async function show(n) {
  if (n.at <= storage.get('live.lastNotice', 0)) return; // seen before the connection dropped
  storage.set('live.lastNotice', n.at);
  if (!noticesWanted()) return;
  if (document.visibilityState === 'visible') {
    const { view, parts } = state.route, main = state.boot?.agents?.find(a => a.id === n.profile)?.chat?.id;
    if (view === 'chats' && parts[0] === n.profile && (parts[1] || main) === n.session_id) return; // it is on the screen
    popup({ title: n.title, text: n.text, profile: n.profile, onTap: () => go(hashOf(n)) });
    return;
  }
  if (noticeState() !== 'on') return;
  const reg = await navigator.serviceWorker.ready; // the same tag as the push, so it is never shown twice
  await reg.showNotification(n.title, { body: n.text, tag: n.id, icon: pictureOf(n.profile) || '/assets/icon-192.png', data: { hash: hashOf(n) } });
}

const catchUp = () => api(`/api/live/notices?after=${storage.get('live.lastNotice', 0)}`).then(r => { for (const n of r.notices.slice(-3)) show(n); }).catch(() => {});

export function initNotices() {
  if (!storage.get('live.lastNotice', 0)) storage.set('live.lastNotice', Date.now() / 1000);
  on('ws:notice', (m) => show(m.notice));
  on('live', (m) => { if (m.connected) catchUp(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) catchUp(); });
  if (!supported()) return;
  navigator.serviceWorker.addEventListener('message', (e) => { if (e.data?.type === 'open') go(e.data.hash); });
  navigator.serviceWorker.register('/sw.js').then(() => { if (noticesWanted()) subscribe(); }).catch(() => {});
}
