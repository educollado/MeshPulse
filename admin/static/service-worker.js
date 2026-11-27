const CACHE_NAME = 'meshpulse-static-v59';
const STATIC_ASSETS = [
  '/static/style.css',
  '/static/dashboard.css',
  '/static/dashboard-mobile.css',
  '/static/details.css',
  '/static/node-insights.css',
  '/static/chart-metrics.css',
  '/static/filter.css',
  '/static/node-map.css',
  '/static/owned-nodes.css',
  '/static/configuration.css',
  '/static/mqtt-sharing.css',
  '/static/nodes.css',
  '/static/devices.css',
  '/static/backups.css',
  '/static/activity-filter.css',
  '/static/observed-list.css',
  '/static/interactive-map.css',
  '/static/groups.css',
  '/static/mfa.css',
  '/static/pwa.css',
  '/static/navigation.css',
  '/static/density.css',
  '/static/hacker-theme.css',
  '/static/app.js',
  '/static/device-config.js',
  '/static/channel-sharing.js',
  '/static/manifest.webmanifest',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)));
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(names.filter((name) => name !== CACHE_NAME).map((name) => caches.delete(name))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || !url.pathname.startsWith('/static/')) return;
  const fromCache = () => caches.match(event.request, {ignoreSearch: true});
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response.ok) {
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, response.clone()));
          return response;
        }
        return fromCache().then((cached) => cached || response);
      })
      .catch(fromCache)
  );
});
