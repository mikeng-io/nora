// Where the opened page is Circle, asks for what draws its map and for the first piece of it while the app is still on its way.
// The build says what MAP is. src/map/pieces.ts takes the piece, unless the device has it from before.
if (location.pathname === "/circle") try {
  for (const [rel, as, href] of MAP.code) document.head.append(Object.assign(document.createElement("link"), { rel, as, href, referrerPolicy: "no-referrer" }));
  // Read to its end, or the browser would not keep it.
  fetch(MAP.worker, { referrerPolicy: "no-referrer" }).then((answer) => answer.blob()).catch(() => {});
  const ask = () => fetch(MAP.city, { cache: "no-store", referrerPolicy: "no-referrer", headers: { range: "bytes=0-16383" } });
  globalThis.noraMap = caches.match(`${location.origin}${MAP.city}?0-16384`).then((held) => (held ? null : ask()), ask);
  globalThis.noraMap.catch(() => {});
} catch { /* the page asks by itself */ }
