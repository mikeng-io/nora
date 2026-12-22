// Keeps the app itself on the device, so it opens with no network. Only the page and the files
// it is built from pass through here; nothing Nora holds does. The build says what APP is.
const NAME = `app-${APP.version}`;
const SAME = { ignoreVary: true }; // a server may vary on who asks from where; these files do not

addEventListener("install", (e) => e.waitUntil(caches.open(NAME).then((c) => c.addAll(["/", ...APP.files]))));

// A new version starts once every page of the old one is closed, never in the middle of use.
addEventListener("activate", (e) => e.waitUntil(
  caches.keys().then((all) => Promise.all(all.filter((n) => n !== NAME).map((n) => caches.delete(n)))),
));

addEventListener("fetch", (e) => {
  const { origin, pathname } = new URL(e.request.url);
  if (e.request.method !== "GET" || origin !== location.origin) return;
  // The server answers for every address it can; the kept page only stands in when nothing answers.
  if (e.request.mode === "navigate") e.respondWith(fetch(e.request).catch(() => caches.match("/", SAME)));
  else if (pathname.startsWith("/assets/")) e.respondWith(kept(e.request));
});

/** A built file never changes under its name, so one copy is enough. */
async function kept(request) {
  const cache = await caches.open(NAME);
  const held = await cache.match(request, SAME);
  if (held) return held;
  const answer = await fetch(request);
  if (answer.ok) await cache.put(request, answer.clone());
  return answer;
}
