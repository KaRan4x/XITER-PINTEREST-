self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => new Response(
      'Server so raha hai ya restart ho raha hai. 1-2 minute baad dobara kholo.',
      {headers: {'Content-Type': 'text/plain; charset=utf-8'}})));
  }
});
