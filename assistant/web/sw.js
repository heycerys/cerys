'use strict';
// Service worker for Cerys: push notifications, and the app shell for when home can't be reached.
// Only the app's own static files are cached (page, script, styles, icons): never /api/*, so no conversation,
// photo or note is ever stored by the service worker. Network first: a new version always wins when home answers;
// the cached copy only opens the app (and its "can't reach home" mode) when it doesn't.
const SHELL = 'cerys-shell-cerys31';
const SHELL_FILES = ['/', '/words.js?v=cerys31', '/chat-words.js?v=cerys31', '/chat-files.js?v=cerys31', '/vendor/highlight/highlight.min.js?v=11.13.0', '/vendor/highlight/files.js?v=11.13.0', '/app.js?v=cerys31', '/styles.css?v=cerys31', '/brain.js?v=cerys31', '/app-data.js?v=cerys31', '/planner.js?v=cerys31', '/overview.js?v=cerys31', '/models.js?v=cerys31', '/telegram.js?v=cerys31', '/skills.js?v=cerys31', '/freedom.js?v=cerys31', '/activity.js?v=cerys31', '/agents.js?v=cerys31',
  '/planner-dates.js?v=cerys31', '/tasks.js?v=cerys31', '/planner-tasks.js?v=cerys31', '/voice-worklet.js', '/manifest.json',
  '/icons/icon-180.png', '/icons/icon-192.png', '/icons/icon-512.png'];

self.addEventListener('install', (e) => {
  e.waitUntil((async () => {
    const cache = await caches.open(SHELL);
    // One by one, so a missing icon doesn't stop the rest.
    await Promise.all(SHELL_FILES.map((f) => cache.add(new Request(f, { cache: 'reload' })).catch(() => {})));
    await self.skipWaiting();
  })());
});
self.addEventListener('activate', (e) => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k !== SHELL) await caches.delete(k);
  await self.clients.claim();
})()));

function isShell(url) {
  return url.origin === self.location.origin && !url.pathname.startsWith('/api/') &&
    (url.pathname === '/' || SHELL_FILES.some((f) => f.split('?')[0] === url.pathname));
}
self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (!isShell(url) && req.mode !== 'navigate') return;         // the API and everything else: straight to the network
  event.respondWith((async () => {
    try {
      const res = await fetch(req);
      if (res.ok && isShell(url)) (await caches.open(SHELL)).put(req, res.clone());
      return res;
    } catch (err) {
      const hit = await caches.match(req) || (req.mode === 'navigate' ? await caches.match('/') : null);
      if (hit) return hit;
      throw err;
    }
  })());
});

function safeAppUrl(value) {
  // Only an address on this same app: never another origin, javascript:, or data:.
  const text = typeof value === 'string' ? value.trim() : '';
  if (!text || !text.startsWith('/') || text.startsWith('//')) return '/';
  try {
    const u = new URL(text, self.location.origin);
    return u.origin === self.location.origin ? u.pathname + u.search + u.hash : '/';
  } catch { return '/'; }
}

self.addEventListener('push', (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch { data = {}; }
  const title = data.title || 'Cerys';
  const options = {
    body: data.body || '',
    tag: data.tag || 'cerys',
    icon: '/icons/icon-192.png',
    badge: '/icons/icon-192.png',
    data: { url: safeAppUrl(data.url) },
    silent: false,
    requireInteraction: !!data.alarm,
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const url = safeAppUrl(event.notification.data && event.notification.data.url);
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of all) {
      if ('focus' in client) { client.postMessage({ open: url }); await client.focus(); return; }
    }
    if (self.clients.openWindow) await self.clients.openWindow(url);
  })());
});
