// Vero's service worker. It does one thing: show a push notification and, when it is
// clicked, open Vero. No caching and no fetch handler, so it never sits between the page
// and the server. A notification only ever opens a page on this origin.

function sameOriginPath(value) {
  if (typeof value !== "string" || !value.startsWith("/") || value.startsWith("//") || value.includes("\\")) return "/";
  try {
    const url = new URL(value, self.location.origin);
    return url.origin === self.location.origin ? url.pathname + url.search : "/";
  } catch {
    return "/";
  }
}

const text = (v, n) => (typeof v === "string" ? v.slice(0, n) : "");

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = {};
  }
  const title = text(data.title, 200) || "Vero";
  event.waitUntil(
    self.registration.showNotification(title, {
      body: text(data.body, 500),
      tag: text(data.tag, 64) || undefined,
      icon: "/vero-mark.png",
      badge: "/vero-mark.png",
      data: { url: sameOriginPath(data.url) },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const path = sameOriginPath(event.notification.data && event.notification.data.url);
  const target = new URL(path, self.location.origin).href;
  event.waitUntil(
    (async () => {
      const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const client of open) {
        if (new URL(client.url).origin !== self.location.origin) continue;
        await client.focus();
        return client.navigate(target);
      }
      return self.clients.openWindow(target);
    })(),
  );
});
