// VCMS service worker
// Strategy: network-first for app files (HTML/JS/CSS/JSON) fetched with
// cache:'no-store' so a fresh deploy ALWAYS shows up on next load (no more
// stale pages from the browser HTTP cache). Falls back to a cached copy when
// offline. Images/icons are cache-first for speed. API calls to the backend
// and Supabase (cross-origin) are never touched — they go straight to network.

const CACHE = 'vcms-v20261218-allocation-correction';
const APP_SHELL = [
  'store-deliveries.html','js/store-deliveries.js?v=1','js/store-photo.js?v=1','css/store.css?v=20261118-deliveries',
  'js/report-images.js?v=20261114-private',
  'css/attendance-views.css?v=20261022-1','css/worker-photos.css?v=20261022-1','js/worker-photos.js?v=20261022-1','js/worker-photo-editor.js?v=20261022-1',
  'js/worker-card-input.js?v=20261112-paste1','js/worker-card-print.js?v=20261114-sample-rules','js/worker-card-geometry.js?v=20261023-delete1','js/worker-card-tools.js?v=20261023-delete1','worker-cards.html','css/worker-cards.css?v=20261023-delete1','js/worker-cards.js?v=20261114-sample-rules','js/document-masking.js?v=20261023-delete1',
  'css/attendance-desktop.css?v=20261020-1','js/attendance-desktop.js?v=20261020-1',
  'js/verification-export.js?v=20261016-1',
  'sic-register.html','css/sic-register.css?v=20261021-role2','js/sic-domain.js?v=20261021-role2','js/sic-card-data.js?v=20261021-role2','js/sic-card-reader.js?v=20261021-1','js/sic-register.js?v=20261114-private-images',
  'js/pr-support.js?v=private-20261010-2',
  'js/attendance-completion.js?v=20261002-1','./','home.html','attendance.html','request.html','whatsapp.html','dpr.html','dpr-projects.html','pcs-dashboard.html','pcs-report.html','camera.html','camera-settings.html','camera-photos.html','tipper-trucks.html','js/tipper.js?v=20261007-1','js/tipper-shared.js?v=20261007-1','lifting.html','css/lifting.css','js/lifting.js?v=20260930-1','audit-log.html','camera-manifest.json',
  'css/app.css','css/assistant.css?v=20260828-1','js/core-bundle.js?v=20260904-history1','js/auth.js?v=20260930-upload2','js/ui.js?v=20260825-ui5','js/pcs-dpr.js?v=20260905-navyheaders','js/shell.js?v=20261118-store','js/workflow.js?v=20260927-1','js/chatbot.js?v=20260828-1','vendor/heic2any.min.js?v=0.0.4','js/camera-queue.js?v=20260814-2','js/camera-capture.js?v=20260814-13','icons/icon-192.png'
];

self.addEventListener('install', (e) => {
  e.waitUntil((async()=>{
    const c=await caches.open(CACHE);
    await Promise.all(APP_SHELL.map(u=>c.add(u).catch(()=>null)));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)));
    await self.clients.claim();
  })());
});

self.addEventListener('message', (e) => {
  if (e.data && e.data.type === 'SKIP_WAITING') self.skipWaiting();
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  let url;
  try { url = new URL(req.url); } catch (_) { return; }

  // Only manage same-origin GET requests. Everything else (POST, and all
  // cross-origin calls like the FastAPI backend or Supabase) passes through
  // to the network untouched and is never cached.
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;

  const isAppFile =
    req.mode === 'navigate' || /\.(html|js|mjs|css|json)$/i.test(url.pathname);

  if (isAppFile) {
    // Network-first, bypassing the browser HTTP cache so deploys are instant.
    e.respondWith((async () => {
      try {
        const fresh = await fetch(req, { cache: 'no-store' });
        if (fresh && fresh.ok) {
          const cache = await caches.open(CACHE);
          cache.put(req, fresh.clone());
        }
        return fresh;
      } catch (err) {
        const cached = await caches.match(req);
        if (cached) return cached;
        if (req.mode === 'navigate') {
          const home = (await caches.match('home.html')) || (await caches.match('./'));
          if (home) return home;
        }
        throw err;
      }
    })());
    return;
  }

  // Static assets (images, icons, fonts): cache-first, refresh in background.
  e.respondWith((async () => {
    const cached = await caches.match(req);
    if (cached) {
      fetch(req)
        .then((res) => { if (res && res.ok) caches.open(CACHE).then((c) => c.put(req, res.clone())); })
        .catch(() => {});
      return cached;
    }
    const res = await fetch(req);
    if (res && res.ok) {
      const cache = await caches.open(CACHE);
      cache.put(req, res.clone());
    }
    return res;
  })());
});




