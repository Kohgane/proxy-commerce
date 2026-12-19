// sw.js — Phase 147 Service Worker (고가브릿지 PWA) · v39-M 앱셸 캐시(정직: 동적 데이터 미캐시)
const CACHE_NAME = 'gogabridj-v39';
// 앱 셸(정적 자산)만 캐시 — 대시보드/주문 등 동적 데이터 페이지는 캐시하지 않는다(스테일 가짜 데이터 방지).
const STATIC_ASSETS = [
  '/seller/static/seller.css',
  '/seller/static/seller.js',
  '/seller/static/cs_mobile.js',
  '/seller/static/manifest.webmanifest',
  '/seller/static/offline.html',
];
// 오프라인 폴백 = 정직한 '오프라인' 안내 페이지(저장 데이터 미노출).
const OFFLINE_FALLBACK = '/seller/static/offline.html';

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(STATIC_ASSETS).catch(() => {}))
  );
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k.startsWith('gogabridj-v') && k !== CACHE_NAME).map(k => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  // 동일 출처만 가로챈다
  if (url.origin !== self.location.origin) return;

  // 동적 페이지 네비게이션: 항상 네트워크 우선(실시간 데이터). 오프라인이면 정직한 오프라인 페이지.
  //   캐시에서 동적 데이터를 되돌려주지 않는다(스테일/가짜 데이터 방지).
  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request).catch(() => caches.match(OFFLINE_FALLBACK))
    );
    return;
  }

  // 배포 뒤 같은 주소의 파일도 재검증한다. 오프라인 복사본은 지정한 앱 셸만 유지한다.
  if (url.pathname.startsWith('/seller/static/')) {
    event.respondWith(loadStatic(event.request, url));
  }
});

async function loadStatic(request, url) {
  let response;
  try {
    response = await fetch(request, { cache: 'no-cache' });
  } catch (error) {
    const cached = await caches.match(request);
    if (cached) return cached;
    throw error;
  }
  if (response.ok && !response.redirected && !url.search && STATIC_ASSETS.includes(url.pathname)) {
    try {
      const cache = await caches.open(CACHE_NAME);
      await cache.put(request, response.clone());
    } catch { /* 저장 공간이 없어도 받은 파일은 돌려준다. */ }
  }
  return response;
}

// Web Push 알림 처리
self.addEventListener('push', event => {
  if (!event.data) return;
  let data = {};
  try { data = event.data.json(); } catch (e) { data = { title: '알림', body: event.data.text() }; }
  const title = data.title || 'gogabridj';
  const options = {
    body: data.body || '',
    icon: data.icon || undefined,
    badge: undefined,
    data: { url: data.url || '/seller/dashboard' },
    requireInteraction: false,
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  let url = '/seller/dashboard';
  try {
    const target = new URL(event.notification.data?.url || url, self.location.origin);
    if (target.origin === self.location.origin && target.pathname.startsWith('/seller/')) url = target.href;
  } catch { /* 잘못된 링크는 홈으로 */ }
  event.waitUntil(clients.openWindow(url));
});
