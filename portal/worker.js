// Keeps the app itself on the device, so it opens with no network. Only the page and the files
// it is built from pass through here; nothing Nora holds does. The build says what APP is.
const NAME = `app-${APP.version}`;
const SAME = { ignoreVary: true }; // a server may vary on who asks from where; these files do not

addEventListener("install", (e) => e.waitUntil(caches.open(NAME).then((c) => c.addAll(["/", ...APP.files]))));

// A new version has its turn once every page of the old one is closed, for it throws away the files that those still need. A page that is loaded anew has it sooner.
addEventListener("activate", (e) => e.waitUntil(
  caches.keys().then((all) => Promise.all(all.filter((n) => n !== NAME && n !== "notice" && !n.startsWith("map-")).map((n) => caches.delete(n))))
    // The page that brought the first of them here is its own from now on, or the next version would not wait for it to close.
    .then(() => clients.claim()),
));

addEventListener("fetch", (e) => {
  const { origin, pathname } = new URL(e.request.url);
  if (e.request.method !== "GET" || origin !== location.origin) return;
  // What the API gives to be opened and what the issuer answers are no pages of the app, and the way back from a platform's sign-in holds its answer, so none passes through here.
  if (e.request.mode === "navigate") /^\/(v1|oauth2|self-service)\//.test(pathname) || e.respondWith(page(e.request));
  else if (pathname.startsWith("/assets/")) e.respondWith(kept(e.request));
});

/** The page of the newest version that is wholly on this device: the one that waits for its turn, or else this one. It is the same for every address and says nothing of anybody. */
async function held() {
  const all = registration.waiting ? (await caches.keys()).filter((n) => n.startsWith("app-")).reverse() : [NAME];
  // One that broke off while it was taken in has left an empty place, which is no version.
  for (const cacheName of all) {
    const page = await caches.match("/", { ...SAME, cacheName });
    if (page) return page;
  }
}

/** A page opens from the device at once. While it is open a newer version is looked for, and the next page to be loaded has that (src/shell/newer.ts). Where none is kept the server is asked. */
const page = async (request) => (await held()) ?? fetch(request);

/** A built file never changes under its name, so one copy is enough, whichever version took it in. */
async function kept(request) {
  const cache = await caches.open(NAME);
  const held = await caches.match(request, SAME);
  if (held) return held;
  const answer = await fetch(request);
  if (answer.ok) await cache.put(request, answer.clone());
  return answer;
}

/** What a notice says where the page has left nothing in its reader's language. It is the same for every message and names nobody. */
const NOTICE = { title: "Nora", body: "Nora wrote to you." };
// Whatever a push might carry is not read: that she wrote is all a device is told.
addEventListener("push", (e) => e.waitUntil((async () => {
  const { title, body } = await caches.match("/notice", { cacheName: "notice" }).then((kept) => kept.json()).catch(() => NOTICE);
  await registration.showNotification(title, { body, tag: "nora", renotify: true, icon: "/icons/icon-192.png" });
})()));

/** Where there is no conversation: a file in a tab of its own, and what is read without signing in. */
const NO_TALK = /^\/(v1|sign-in|set-up|approve|privacy|terms)(\/|$)/;
addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const all = await clients.matchAll({ type: "window", includeUncontrolled: true });
    const open = all.find(({ url }) => !NO_TALK.test(new URL(url).pathname));
    if (!open) return clients.openWindow("/?talk");
    open.postMessage("talk");
    return open.focus();
  })());
});

// The browser's push service gave it another address. Nora takes it for the device of this very session alone.
addEventListener("pushsubscriptionchange", (e) => e.waitUntil((async () => {
  const applicationServerKey = e.oldSubscription?.options.applicationServerKey;
  const made = e.newSubscription ?? (applicationServerKey && await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey }));
  const device = made && (await (await fetch("/v1/management/notified-devices")).json()).payload?.items.find((d) => d.current);
  if (!device) return;
  await fetch("/v1/management/operations", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: crypto.randomUUID(), kind: "renew_notified_device", subject: device.id, endpoint: made.endpoint }),
  });
})()));
