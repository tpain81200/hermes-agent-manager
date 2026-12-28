// Shows "the agent is done" when the page is closed or asleep. It caches nothing and never touches other requests.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

const show = (n) => self.registration.showNotification(n.title, {
  body: n.text || '', tag: n.id,
  icon: n.picture ? `/api/agents/picture?profile=${encodeURIComponent(n.profile)}&v=${encodeURIComponent(n.picture)}` : '/assets/icon-192.png', badge: '/assets/icon-192.png',
  data: { hash: `#/chats/${n.profile}/${encodeURIComponent(n.session_id)}` } });

self.addEventListener('push', (e) => e.waitUntil((async () => {
  let n; try { n = e.data.json(); } catch { return; }
  const pages = await self.clients.matchAll({ type: 'window' });
  // The page itself shows it when it is on the screen. Safari insists on a notification for every push.
  if (/Chrome|Firefox/.test(self.navigator.userAgent) && pages.some(p => p.visibilityState === 'visible')) return;
  await show(n);
})()));

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const hash = e.notification.data?.hash || '#/';
  e.waitUntil((async () => {
    const page = (await self.clients.matchAll({ type: 'window' }))[0];
    if (!page) return self.clients.openWindow(`/${hash}`);
    page.postMessage({ type: 'open', hash });
    return page.focus();
  })());
});
