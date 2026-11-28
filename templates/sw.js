// Dashy service worker: network-first for the signed-in app shell so deploys apply immediately, with offline cache fallback.
const SHELL = 'dashy-shell-v2';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil((async () => {
  const keys = await caches.keys();
  await Promise.all(keys.filter(k => k !== SHELL).map(k => caches.delete(k)));
  await self.clients.claim();
})()));
self.addEventListener('fetch', e => {
  const r = e.request;
  if (r.method !== 'GET' || r.mode !== 'navigate') return;
  const u = new URL(r.url);
  if (u.origin !== location.origin || u.pathname !== '/') return;
  e.respondWith((async () => {
    const c = await caches.open(SHELL);
    try {
      const res = await fetch(r);
      if (res.ok && !res.redirected && res.headers.get('X-Dashy-Shell') === 'app') {
        c.put('/', res.clone());
      } else if (res.ok && res.headers.get('X-Dashy-Shell') !== 'app') {
        c.delete('/');
      }
      return res;
    } catch (err) {
      const hit = await c.match('/');
      if (hit) return hit;
      throw err;
    }
  })());
});
