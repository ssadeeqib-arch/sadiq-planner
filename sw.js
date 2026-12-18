/* Sadiq planner service worker — makes the app open quickly and work offline. */
const VERSION = "sadiq-planner-v1.12.0";
const SHELL = "sadiq-planner-" + VERSION;
const PRECACHE = ["./", "index.html", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/maskable-512.png", "icons/apple-touch-icon.png", "icons/favicon-32.png", "icons/favicon-48.png", "icons/icon-96.png", "icons/badge-96.png"];
/** On a slow connection, don't wait longer than this for the newest version before opening the saved one. */
const NETWORK_WAIT_MS = 4000;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(PRECACHE.map((u) => new Request(u, { cache: "reload" })))).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches
      .keys()
      .then((ks) => Promise.all(ks.filter((k) => k.startsWith("sadiq-planner-") && k !== SHELL).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

async function cachedPage(req) {
  const c = await caches.open(SHELL);
  return (await c.match(req, { ignoreSearch: true })) || (await c.match("index.html")) || (await c.match("./"));
}

self.addEventListener("fetch", (e) => {
  const req = e.request;
  const url = new URL(req.url);
  // Only the planner's own files. Google sign-in, Firebase and the SEC site always go straight to the network.
  if (req.method !== "GET" || url.origin !== location.origin || !url.pathname.includes("/sadiq-planner/")) return;

  if (req.mode === "navigate" || url.pathname.endsWith(".html") || url.pathname.endsWith(".webmanifest")) {
    // Newest version first, but never leave the app hanging: after a few seconds, open the saved copy
    // and let the download finish in the background for next time.
    const network = fetch(req, { cache: "no-cache" }).then(async (r) => {
      if (r.ok) {
        const c = await caches.open(SHELL);
        await c.put(req.mode === "navigate" ? "index.html" : req, r.clone());
      }
      return r;
    });
    e.waitUntil(network.catch(() => {}));
    e.respondWith(
      (async () => {
        const timeout = new Promise((resolve) => setTimeout(() => resolve(null), NETWORK_WAIT_MS));
        try {
          const first = await Promise.race([network, timeout]);
          if (first && first.ok) return first;
          const saved = await cachedPage(req);
          if (saved) return saved;
          return await network; // nothing saved yet: keep waiting for the network
        } catch {
          return (await cachedPage(req)) || Response.error();
        }
      })(),
    );
    return;
  }

  e.respondWith(caches.match(req, { ignoreSearch: true }).then((hit) => hit || fetch(req)));
});

/* ---------------- notifications ---------------- */

// What this device has already shown (shared with the planner page), so nothing pops up twice.
const FIRED = "sadiq-fired";
const firedUrl = (id) => new URL("__fired/" + encodeURIComponent(id), self.registration.scope).href;
const RELAY_CFG = new URL("__relay/config", self.registration.scope).href;

async function focusedClient() {
  const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  return list.find((c) => c.url.includes("/sadiq-planner/") && c.visibilityState === "visible");
}

// A reminder from the notifier in Sadiq's Google account: it arrives even when the planner is closed.
self.addEventListener("push", (e) => {
  let m = {};
  try {
    m = e.data ? e.data.json() : {};
  } catch {
    m = { title: "Planner", body: e.data ? e.data.text() : "" };
  }
  e.waitUntil(
    (async () => {
      const cache = await caches.open(FIRED);
      const ids = [m.id].concat(m.ids || []).filter(Boolean);
      const already = m.id && !String(m.id).startsWith("test:") ? !!(await cache.match(firedUrl(m.id))) : false;
      const open = await focusedClient();
      if (open) open.postMessage({ type: "push", msg: m });
      if (already && open) return; // the planner on screen has shown it itself
      const task = m.actions === "task" && m.task;
      await self.registration.showNotification(m.title || "Planner", {
        body: m.body || "",
        tag: m.tag || m.id || "planner",
        renotify: !already,
        silent: already,
        requireInteraction: !!m.sticky && !already,
        vibrate: m.sticky ? [300, 150, 300, 150, 300] : [200, 100, 200],
        icon: new URL("icons/icon-192.png", self.registration.scope).href,
        badge: new URL("icons/badge-96.png", self.registration.scope).href,
        data: { url: m.url || "./", taskId: task || undefined, id: m.id },
        actions: task
          ? [
              { action: "done", title: "Mark done" },
              { action: "snooze", title: "Snooze 10 min" },
            ]
          : [],
      });
      await Promise.all(ids.map((id) => cache.put(firedUrl(id), new Response(String(Date.now())))));
    })(),
  );
});

/** Snooze straight from the notification: ask the notifier to ring again in 10 minutes. */
async function snoozeViaRelay(n) {
  const hit = await (await caches.open(FIRED)).match(RELAY_CFG);
  if (!hit) return false;
  const cfg = await hit.json();
  const at = Date.now() + 10 * 60000;
  const taskId = n.data.taskId;
  const r = await fetch(cfg.url, {
    method: "POST",
    headers: { "Content-Type": "text/plain;charset=utf-8" },
    body: JSON.stringify({
      key: cfg.key,
      op: "snooze",
      item: { id: "snooze:" + taskId + ":" + at, at, late: 15 * 60000, title: n.title.replace(/^(Due now|In [^:]+|Snoozed): /, "Snoozed: "), body: n.body, tag: "task-" + taskId, url: "./#tasks", task: taskId, actions: "task", sticky: true, urgent: true },
    }),
  });
  return r.ok;
}

// Tapping a notification opens the planner at the right screen; a task's buttons mark it done or snooze it.
self.addEventListener("notificationclick", (e) => {
  const n = e.notification;
  const data = n.data || {};
  n.close();
  e.waitUntil(
    (async () => {
      const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      const open = list.find((c) => c.url.includes("/sadiq-planner/"));
      if ((e.action === "done" || e.action === "snooze") && data.taskId) {
        if (open) {
          open.postMessage({ type: "reminder-action", action: e.action, taskId: data.taskId });
          if (e.action === "done") return open.focus();
          return;
        }
        if (e.action === "snooze") {
          try {
            if (await snoozeViaRelay(n)) return;
          } catch {
            /* fall back to opening the planner */
          }
        }
        return self.clients.openWindow(new URL("./?ra=" + e.action + "&t=" + encodeURIComponent(data.taskId) + "#tasks", self.registration.scope).href);
      }
      const target = new URL(data.url || "./#prayer", self.registration.scope).href;
      if (open && "focus" in open) {
        if (open.navigate) open.navigate(target).catch(() => {});
        return open.focus();
      }
      return self.clients.openWindow(target);
    })(),
  );
});
