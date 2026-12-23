// What has to be so before any other part of the app is read, so main.tsx takes it in first.
import "./gate/returned";
import { config } from "zod";
import { attempt } from "./shell/store";

// Without this zod tries whether it may run code it makes from text, which the content policy forbids and the browser then reports.
config({ jitless: true });

/** What the portal that stood here before this one kept on the device: what people read, and which lists they had ticked. */
export function forgetOld() {
  attempt(() => indexedDB.deleteDatabase("keyval-store"), undefined);
  // Its pages were drawn with what somebody read in them, and the new worker clears them only once it has taken over.
  attempt(() => void caches.keys().then((all) => Promise.all(all.filter((name) => name.startsWith("nora-pages-")).map((name) => caches.delete(name)))).catch(() => {}), undefined);
  attempt(() => Object.keys(localStorage).filter((key) => key === "nora-theme" || key.startsWith("nora:check:")).forEach((key) => localStorage.removeItem(key)), undefined);
}
forgetOld();
