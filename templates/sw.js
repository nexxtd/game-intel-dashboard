// Dashy service worker: opens the signed-in app instantly from a saved copy, then updates the copy in the background.
const SHELL = 'dashy-shell-v1';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  const r = e.request;
  if (r.method !== 'GET' || r.mode !== 'navigate') return;
  const u = new URL(r.url);
  if (u.origin !== location.origin || u.pathname !== '/') return;
  e.respondWith((async () => {
    const c = await caches.open(SHELL);
    const net = fetch(r).then(res => {
      // only keep the members' app (never the public home page or a login redirect)
      if (res.ok && !res.redirected && res.headers.get('X-Dashy-Shell') === 'app') c.put('/', res.clone());
      else if (res.ok && res.headers.get('X-Dashy-Shell') !== 'app') c.delete('/');
      return res;
    });
    const hit = await c.match('/');
    if (hit) { e.waitUntil(net.catch(() => {})); return hit; }
    return net;
  })());
});
