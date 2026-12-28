// Takes a newer version of the app on by itself, in the middle of a visit: as somebody goes to another page, or comes back to one
// they had left. The app opens from the device (worker.js), so right after a release it is the older one that opens, and the newer
// one is looked for meanwhile. The page is loaded anew where it stands: its address is the same, and place.ts goes back to the place on it.
import type { AnyRouter, ParsedLocation } from "@tanstack/react-router";
import { api } from "../api/client";
import { live } from "../api/noticed";
import { anyOnlyHere } from "./onlyHere";
import { attempt } from "./store";

/** Which version this tab was last loaded anew for. That is done once for each, or a page that came out the same would be loaded without end. */
const TAKEN = "nora/newer";

/** The newest version that is wholly on this device, where that is another than the open one: its page names files that this page does not have. */
async function another(): Promise<string | null> {
  let name: string | undefined, page: string | undefined;
  // One that broke off while it was taken in holds nothing; the one before it may still be newer than this page.
  for (const one of (await caches.keys()).filter((n) => n.startsWith("app-")).reverse()) if ((page = await (await caches.match("/", { cacheName: one, ignoreVary: true }))?.text())) { name = one; break; }
  if (!page || !name) return null;
  const here = new Set([...document.querySelectorAll<HTMLScriptElement | HTMLLinkElement>("script[src], link[href]")].map((e) => new URL("src" in e ? e.src : e.href).pathname));
  return [...page.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].every(([, file]) => here.has(file!)) ? null : name;
}

/** Pages on the way in. What somebody is at there spans several steps and other apps, and is nothing to begin again. */
const WAY_IN = /^\/(sign-in|approve|set-up)(\/|$)/;
/** What is written into. The box for a message measures itself by a second one that nobody sees and that always holds something. */
const FIELDS = "textarea, input:not([type=checkbox], [type=radio], [type=range], [type=hidden], [type=button], [type=submit], [type=file])";

/** What somebody did that is on its way to Nora, by the id of each request. */
const going = new Set<string>();
/** Whether the device's own window to choose a file is open. Meanwhile the page counts as left, and what is chosen comes to this very page. */
let choosing = false;

/** Whether nobody loses anything if the app is loaded anew now. */
const harmless = () => !going.size && !choosing && !anyOnlyHere()
  && ![...document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(FIELDS)].some((field) => !field.closest("[aria-hidden=true]") && field.value.trim())
  && !document.querySelector("dialog[open], [role=dialog], [role=alertdialog]");

/** Follows whether there is a newer version, and takes it on at the first harmless moment. `placeOf` is where a page was left. */
export function takeNewer(router: Pick<AnyRouter, "subscribe" | "history">, worker: ServiceWorkerRegistration, placeOf: (to: ParsedLocation) => number, again = () => location.reload()) {
  let newer: string | null = null;
  const take = (ready?: () => void) => {
    if (!newer || attempt(() => sessionStorage.getItem(TAKEN), null) === newer || !harmless()) return;
    attempt(() => sessionStorage.setItem(TAKEN, newer!), undefined);
    ready?.();
    again();
  };
  // Until all of it is there, what is there of it is no version.
  const look = async () => { if (!worker.installing) newer = await another().catch(() => null); };
  const ask = () => void worker.update().catch(() => {});

  const follow = () => worker.installing?.addEventListener("statechange", () => void look());
  worker.addEventListener("updatefound", follow);
  follow();
  void look();
  // The browser looks by itself only some time after a page was opened, which may be after the first page change.
  ask();
  // The notices come through the server that a release puts another in the place of. So they break off with it, and when they begin again there may be a newer app.
  let begun = live.get();
  live.subscribe(() => { if (live.get()) { if (begun) ask(); begun = true; } });

  api.use({
    onRequest({ request, id }) { if (request.method !== "GET") going.add(id); },
    onResponse({ id }) { going.delete(id); },
    onError({ id }) { going.delete(id); },
  });
  addEventListener("click", ({ target }) => { choosing = target instanceof HTMLInputElement && target.type === "file"; }, true);
  for (const over of ["change", "cancel", "pointerdown", "keydown"]) addEventListener(over, () => { choosing = false; }, true);

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    if (!WAY_IN.test(location.pathname)) take();
    // An app that stays open for days asks for a newer one whenever it is looked at again.
    ask();
  });
  router.subscribe("onBeforeLoad", ({ fromLocation, toLocation, pathChanged }) => {
    if (!fromLocation || !pathChanged || WAY_IN.test(fromLocation.pathname) || WAY_IN.test(toLocation.pathname)) return;
    // The address of the page that is gone to has to stand there before it is loaded, and with it where that page was left.
    take(() => {
      router.history.flush();
      const place = placeOf(toLocation);
      if (place) History.prototype.replaceState.call(history, { ...(history.state as object | null), place }, "");
    });
  });
}
