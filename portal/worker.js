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
  // What the API gives to be opened is no page of the app, and the way back from a platform's sign-in holds its answer, so neither passes through here.
  if (e.request.mode === "navigate") /^\/(v1|self-service)\//.test(pathname) || e.respondWith(page(e.request));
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
