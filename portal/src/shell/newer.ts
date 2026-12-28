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
/** Whether the phone conversation sheet was open when this update reload began, so step.ts reopens it once without losing Back. */
const KEEP_TALK = "nora/newer-talk";

/** Takes the one-time note that an update reload carried the phone conversation sheet across. */
export const keptTalk = () => attempt(() => {
  const kept = sessionStorage.getItem(KEEP_TALK);
  if (kept) sessionStorage.removeItem(KEEP_TALK);
  return !!kept;
}, false);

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

/** Whether nobody loses anything if the app is loaded anew now. On a phone the conversation lies over the page as a dialog, and has its own checks for unsent words and files. */
const harmless = () => !going.size && !choosing && !anyOnlyHere()
  && ![...document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(FIELDS)].some((field) => !field.closest("[aria-hidden=true]") && field.value.trim())
  && !document.querySelector("dialog[open], [role=dialog]:not(.convo), [role=alertdialog]");

/** Follows whether there is a newer version, and takes it on at the first harmless moment. `placeOf` is where a page was left. */
export function takeNewer(router: Pick<AnyRouter, "subscribe" | "history">, worker: ServiceWorkerRegistration, placeOf: (to: ParsedLocation) => number, again = () => location.reload()) {
  let newer: string | null = null, returning = 0;
  const take = (ready?: () => void) => {
    if (!newer || attempt(() => sessionStorage.getItem(TAKEN), null) === newer || !harmless()) return;
    attempt(() => sessionStorage.setItem(TAKEN, newer!), undefined);
    if (!ready && document.querySelector(".convo[role=dialog]")) attempt(() => sessionStorage.setItem(KEEP_TALK, "1"), undefined);
    ready?.();
    again();
  };
  // Until all of it is there, what is there of it is no version.
  const look = async (visit = returning) => {
    if (worker.installing) return;
    newer = await another().catch(() => null);
    if (!visit || visit !== returning) return;
    returning = 0;
    if (!document.hidden && !WAY_IN.test(location.pathname)) take();
  };
  const ask = (onReturn = false) => {
    const visit = onReturn ? ++returning : returning;
    void worker.update().then(() => { if (!worker.installing) void look(visit); }, () => {});
  };

  const follow = () => worker.installing?.addEventListener("statechange", () => void look());
  worker.addEventListener("updatefound", follow);
  follow();
  void look();
  // The browser looks by itself only some time after a page was opened, which may be after the first page change.
  ask();
  // The notices come through the server that a release puts another in the place of. So they break off with it, and when they begin again there may be a newer app.
  let begun = live.get();
  live.subscribe(() => { if (live.get()) { if (begun || returning) ask(); begun = true; } });

  api.use({
    onRequest({ request, id }) { if (request.method !== "GET") going.add(id); },
    onResponse({ id }) { going.delete(id); },
    onError({ id }) { going.delete(id); },
  });
  addEventListener("click", ({ target }) => { choosing = target instanceof HTMLInputElement && target.type === "file"; }, true);
  for (const over of ["change", "cancel", "pointerdown", "keydown"]) addEventListener(over, () => { choosing = false; }, true);
  // Once somebody touches or scrolls a page they came back to, a version that finishes arriving waits for the next stop.
  for (const act of ["pointerdown", "keydown", "scroll"]) addEventListener(act, () => { returning = 0; }, { capture: true, passive: true });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { returning = 0; return; }
    const wayIn = WAY_IN.test(location.pathname);
    if (!wayIn) take();
    // An app that stays open for days asks for a newer one whenever it is looked at again.
    ask(!choosing && !wayIn);
  });
  router.subscribe("onBeforeLoad", ({ fromLocation, toLocation, pathChanged }) => {
    returning = 0;
    if (!fromLocation || !pathChanged || WAY_IN.test(fromLocation.pathname) || WAY_IN.test(toLocation.pathname)) return;
    // The address of the page that is gone to has to stand there before it is loaded, and with it where that page was left.
    take(() => {
      router.history.flush();
      const place = placeOf(toLocation);
      if (place) History.prototype.replaceState.call(history, { ...(history.state as object | null), place }, "");
    });
  });
}
