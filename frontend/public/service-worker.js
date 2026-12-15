/* ParshAgent CRM service worker — offline shell & PWA Web Push Notifications. */
const CACHE = "parshagent-shell-v4";
const SHELL = ["/", "/offline.html"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;

  // Only handle GET requests
  if (req.method !== "GET") return;

  const url = new URL(req.url);

  // Never intercept WebSocket upgrades (wss:// or ws://)
  if (url.protocol === "wss:" || url.protocol === "ws:") return;

  // Never cache API calls
  if (url.pathname.startsWith("/api/")) return;

  // Never intercept cross-origin requests (backend API)
  if (url.origin !== self.location.origin) return;

  // Navigate requests — serve from network, fall back to offline page
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((r) => {
          const copy = r.clone();
          caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {});
          return r;
        })
        .catch(() =>
          caches.match(req).then((cached) =>
            cached || caches.match("/offline.html").then((off) =>
              off || new Response("Offline", { status: 503, headers: { "Content-Type": "text/plain" } })
            )
          )
        )
    );
    return;
  }

  // Static assets — cache first, network fallback
  event.respondWith(
    caches.match(req).then((cached) => {
      if (cached) return cached;
      return fetch(req)
        .then((r) => {
          if (!r || r.status !== 200 || r.type === "opaque") return r;
          const copy = r.clone();
          caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {});
          return r;
        })
        .catch(() => cached || new Response("", { status: 408 }));
    })
  );
});

// ── PWA & Browser Web Push Notification Handler ──
self.addEventListener("push", (event) => {
  let payload = {
    title: "ParshAgent CRM Alert",
    body: "You have a new lead or WhatsApp message.",
    url: "/whatsapp",
    tag: "parshagent-alert",
    icon: "/images/ParshAgent_icon_only.png",
    badge: "/images/ParshAgent_icon_only.png",
  };

  if (event.data) {
    try {
      const parsed = event.data.json();
      payload = { ...payload, ...parsed };
    } catch (_) {
      payload.body = event.data.text() || payload.body;
    }
  }

  const options = {
    body: payload.body,
    icon: payload.icon || "/images/ParshAgent_icon_only.png",
    badge: payload.badge || "/images/ParshAgent_icon_only.png",
    tag: payload.tag || "parshagent-alert",
    renotify: true,
    vibrate: [200, 100, 200],
    data: {
      url: payload.url || "/whatsapp",
      category: payload.category || "general",
    },
  };

  event.waitUntil(self.registration.showNotification(payload.title, options));
});

// ── Notification Click -> Focus App Tab or Open Target Route ──
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetPath = (event.notification.data && event.notification.data.url) || "/whatsapp";
  const targetUrl = new URL(targetPath, self.location.origin).href;

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if (client.url.startsWith(self.location.origin) && "focus" in client) {
          client.focus();
          if ("navigate" in client) {
            return client.navigate(targetUrl);
          }
          return client;
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
    })
  );
});
