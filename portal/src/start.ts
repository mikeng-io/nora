// What has to be so before any other part of the app is read, so main.tsx takes it in first.
import { config } from "zod";
import { attempt } from "./shell/store";

// Without this zod tries whether it may run code it makes from text, which the content policy forbids and the browser then reports.
config({ jitless: true });

/** What the portal that stood here before this one kept on the device: what people read, and which lists they had ticked. */
export function forgetOld() {
  attempt(() => indexedDB.deleteDatabase("keyval-store"), undefined);
  attempt(() => Object.keys(localStorage).filter((key) => key === "nora-theme" || key.startsWith("nora:check:")).forEach((key) => localStorage.removeItem(key)), undefined);
}
forgetOld();
