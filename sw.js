self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => new Response(
      'The server is waking up or restarting. Please reopen in 1-2 minutes.',
      {headers: {'Content-Type': 'text/plain; charset=utf-8'}})));
  }
});
