// FABOuanes ERP — Robust PWA Service Worker v2.44
const CACHE_NAME = 'fabouanes-v2.45';

const STATIC_ASSETS = [
  '/static/offline.html',
  '/static/css/bootstrap.min.css',
  '/static/css/bootstrap-icons.css',
  '/static/css/fonts/bootstrap-icons.woff2',
  '/static/dist/bundle.min.css',
  '/static/fonts/PlusJakartaSans-0.woff2',
  '/static/fonts/PlusJakartaSans-1.woff2',
  '/static/fonts/PlusJakartaSans-2.woff2',
  '/static/fonts/PlusJakartaSans-3.woff2',
  '/static/js/bootstrap.bundle.min.js',
  '/static/js/chart.umd.min.js',
  '/static/js/main.js',
  '/static/js/modules/theme.js',
  '/static/js/modules/api.js',
  '/static/js/modules/layout.js',
  '/static/js/modules/forms.js',
  '/static/js/modules/tables.js',
  '/static/js/modules/notifications.js',
  '/static/js/modules/contextMenu.js',
  '/static/js/modules/mobileShell.js',
  '/static/js/modules/ripple.js',
  '/static/js/modules/audio.js',
  '/static/js/modules/shortcuts.js',
  '/static/js/modules/instantNav.js',
  '/static/js/modules/dashboard-fonts.js',
  '/static/js/modules/dashboard.js',
  '/static/js/offline-db.js',
  '/static/js/offline-sync.js',
  '/static/manifest.json',
  '/static/icon-512.png',
  '/static/icon-192.png',
  '/static/favicon.png'
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(STATIC_ASSETS).catch((err) => {
        console.warn("[SW] Dynamic asset cache warn:", err);
      });
    })
  );
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames
          .filter((name) => name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      );
    }).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (!request) return;

  // Ignore non-GET, auth, admin, assistant, or sensitive routes (never cache private data)
  const urlPath = (() => {
    try { return new URL(request.url).pathname; } catch (_) { return request.url; }
  })();
  if (
    request.method !== 'GET' ||
    urlPath.startsWith('/login') ||
    urlPath.startsWith('/logout') ||
    urlPath.startsWith('/auth/') ||
    urlPath.startsWith('/admin') ||
    urlPath.startsWith('/api/admin/') ||
    urlPath.startsWith('/assistant') ||
    urlPath.startsWith('/api/assistant/')
  ) {
    return;
  }

  const isCacheableResponse = (response) => {
    if (!response || response.status !== 200 || response.type !== 'basic') return false;
    const cc = (response.headers.get('cache-control') || '').toLowerCase();
    return !cc.includes('no-store') && !cc.includes('private');
  };

  // API v1 & Mobile read queries: Network-First; private/no-store responses are never stored in SW cache
  if (urlPath.startsWith('/api/v1/') || urlPath.startsWith('/api/mobile/')) {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const cc = (response.headers.get('cache-control') || '').toLowerCase();
          if (isCacheableResponse(response) && cc.includes('public')) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
          }
          return response;
        })
        .catch(() => caches.match(request))
    );
    return;
  }

  // HTML Page Navigation: Network first, fall back to offline.html (do not persist private HTML pages)
  if (request.mode === 'navigate' || request.headers.get('accept')?.includes('text/html')) {
    event.respondWith(
      fetch(request).catch(() => caches.match('/static/offline.html'))
    );
    return;
  }

  // Static Assets ONLY (/static/*): Cache first, background revalidate
  if (!urlPath.startsWith('/static/')) {
    return;
  }

  event.respondWith(
    caches.match(request).then((cachedResponse) => {
      const fetchPromise = fetch(request).then((networkResponse) => {
        if (isCacheableResponse(networkResponse)) {
          const copy = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
        }
        return networkResponse;
      });

      if (cachedResponse) {
        // Run background revalidation silently
        fetchPromise.catch(() => {});
        return cachedResponse;
      }
      return fetchPromise.catch(async (err) => {
        const fallback = await caches.match(request, { ignoreSearch: true });
        if (fallback) return fallback;
        throw err;
      });
    })
  );
});
