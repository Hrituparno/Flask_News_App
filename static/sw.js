/* NewsFlash X service worker: just enough to open the app offline.
 *
 * - Pages: network first (4 s), then the last cached copy, then the Saved page
 *   shell, which renders the reading list from LocalStorage with no network.
 * - App files (CSS/JS/Bootstrap): served from cache, refreshed in the background.
 * - API calls and images are never cached here; saved stories carry their own
 *   text in LocalStorage, and missing images fall back to gradient placeholders.
 */
// The server replaces __ASSET_VERSION__ with the deploy's commit (app.py), so
// every release gets a fresh cache automatically: activate() deletes the old
// one, and the shell below is the exact versioned files this release's HTML loads.
const V = '__ASSET_VERSION__';
const VERSION = `nfx-${V}`;
const SHELL = [
  '/bookmarks',
  `/static/style.css?v=${V}`,
  `/static/js/core.js?v=${V}`,
  `/static/js/analyze.js?v=${V}`,
  `/static/js/ask.js?v=${V}`,
  `/static/js/commute.js?v=${V}`,
  `/static/js/saved.js?v=${V}`,
  `/static/js/coverage.js?v=${V}`,
  `/static/js/semantic-core.js?v=${V}`,
  `/static/js/semantic.js?v=${V}`,
  `/static/js/follow.js?v=${V}`,
  `/static/js/glossary.js?v=${V}`,
  `/static/js/quiz.js?v=${V}`,
  `/static/js/share.js?v=${V}`,
  `/static/js/story.js?v=${V}`,
  'https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css',
  'https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js',
];

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(VERSION);
    // One unreachable file (e.g. the CDN) must not abort the whole install.
    await Promise.allSettled(SHELL.map((url) => cache.add(new Request(url, { cache: 'reload' }))));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k)));
    await self.clients.claim();
  })());
});

function timeout(ms) {
  return new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), ms));
}

async function networkFirstPage(request) {
  const cache = await caches.open(VERSION);
  try {
    const response = await Promise.race([fetch(request), timeout(4000)]);
    if (response.ok) cache.put(request, response.clone());
    return response;
  } catch {
    return (await cache.match(request, { ignoreSearch: false }))
      || (await cache.match('/bookmarks'))
      || new Response('<h1>Offline</h1><p>Open NewsFlash once while online to enable offline reading.</p>',
        { headers: { 'Content-Type': 'text/html; charset=utf-8' }, status: 503 });
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(VERSION);
  const cached = await cache.match(request);
  const refresh = fetch(request).then((response) => {
    if (response.ok || response.type === 'opaque') cache.put(request, response.clone());
    return response;
  }).catch(() => cached);
  return cached || refresh;
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);

  if (request.mode === 'navigate') {
    event.respondWith(networkFirstPage(request));
    return;
  }
  const isAppFile = (url.origin === self.location.origin && url.pathname.startsWith('/static/'))
    || url.href.startsWith('https://cdn.jsdelivr.net/npm/bootstrap@');
  if (isAppFile) event.respondWith(staleWhileRevalidate(request));
  // Everything else (API, images, fonts) goes straight to the network.
});
