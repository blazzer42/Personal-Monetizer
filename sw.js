// Installable app shell. Pages and state come from the network first, with the last copy
// used offline. Charts are kept by content hash, so they load once.
const SHELL = 'studio-shell-4f42d55fae';
// Renamed when the site became encrypted: the readable copies of the old version are deleted.
const DATA = 'studio-data-2';
const MEDIA = 'studio-media-2';
const MAX_CHARTS = 60;
const FILES = ['./', 'app.css?v=4f42d55fae', 'core.js?v=4f42d55fae', 'vault.js?v=4f42d55fae', 'app.js?v=4f42d55fae', 'manifest.webmanifest', 'icon-192.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  const keep = [SHELL, DATA, MEDIA];
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => !keep.includes(k)).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

async function networkFirst(req, cacheName, key) {
  const cache = await caches.open(cacheName);
  try {
    const res = await fetch(req);
    if (res.ok) await cache.put(key, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(key);
    if (hit) return hit;
    throw err;
  }
}

async function chart(req) {
  const cache = await caches.open(MEDIA);
  const hit = await cache.match(req);
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok) {
    await cache.put(req, res.clone());
    const keys = await cache.keys();
    await Promise.all(keys.slice(0, Math.max(0, keys.length - MAX_CHARTS)).map(k => cache.delete(k)));
  }
  return res;
}

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (/\/state\.(json|enc)$/.test(url.pathname)) {
    // The page adds ?t=… to skip the CDN cache: store one copy, not one per refresh.
    e.respondWith(networkFirst(e.request, DATA, url.origin + url.pathname));
  } else if (/\/(media|f)\//.test(url.pathname) && url.searchParams.has('v')) {
    e.respondWith(chart(e.request));
  } else if (e.request.mode === 'navigate') {
    e.respondWith(networkFirst(e.request, SHELL, new URL('./', location.href).href));
  } else {
    e.respondWith(networkFirst(e.request, SHELL, e.request));
  }
});
