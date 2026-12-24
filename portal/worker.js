// Keeps the app itself on the device, so it opens with no network. Only the page and the files
// it is built from pass through here; nothing Nora holds does. The build says what APP is.
const NAME = `app-${APP.version}`;
const SAME = { ignoreVary: true }; // a server may vary on who asks from where; these files do not

addEventListener("install", (e) => e.waitUntil(caches.open(NAME).then((c) => c.addAll(["/", ...APP.files]))));

// A new version starts once every page of the old one is closed, never in the middle of use.
addEventListener("activate", (e) => e.waitUntil(
  caches.keys().then((all) => Promise.all(all.filter((n) => n !== NAME && n !== "notice").map((n) => caches.delete(n)))),
));

addEventListener("fetch", (e) => {
  const { origin, pathname } = new URL(e.request.url);
  if (e.request.method !== "GET" || origin !== location.origin) return;
  // What the API gives to be opened and what the issuer answers are no pages of the app, and the way back from a platform's sign-in holds its answer, so none passes through here.
  if (e.request.mode === "navigate") /^\/(v1|oauth2|self-service)\//.test(pathname) || e.respondWith(page(e.request));
  else if (pathname.startsWith("/assets/")) e.respondWith(kept(e.request));
});

/** How long a page is waited for, in ms, where one is kept. */
const PATIENCE = 4000;
/** What a tunnel or a proxy answers for a server that is away. Any other answer is the server's own. */
const away = ({ status }) => (status >= 502 && status <= 504) || (status >= 520 && status <= 530);

/** The server answers for every address it can; the kept page only stands in when it does not. */
async function page(request) {
  const answer = fetch(request).catch(() => undefined);
  const first = await Promise.race([answer, new Promise((late) => setTimeout(late, PATIENCE))]);
  if (first && !away(first)) return first;
  return (await caches.match("/", SAME)) ?? (await answer) ?? Response.error();
}

/** A built file never changes under its name, so one copy is enough. */
async function kept(request) {
  const cache = await caches.open(NAME);
  const held = await cache.match(request, SAME);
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
const NO_TALK = /^\/(v1|sign-in|approve|privacy|terms)(\/|$)/;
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
