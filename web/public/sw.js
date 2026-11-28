/* Agentic Bay service worker: shows Web Push notifications (registered from Settings → Security). */
self.addEventListener("push", (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch {
    payload = { title: "Agentic Bay", body: event.data ? event.data.text() : "" };
  }
  event.waitUntil(
    self.registration.showNotification(payload.title || "Agentic Bay", {
      body: payload.body || "",
      tag: payload.notificationId,
      icon: "/favicon.ico",
      data: { notificationId: payload.notificationId, type: payload.type },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = "/user-dashboard/sessions";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      for (const client of windows) {
        if (new URL(client.url).origin === self.location.origin && "focus" in client) return client.focus();
      }
      return self.clients.openWindow(target);
    }),
  );
});
