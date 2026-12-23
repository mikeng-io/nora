// This browser as one that can be told that Nora wrote. It knows nothing of who is signed in.
import { sampled } from "../api/demo";
import { t } from "../i18n";
import { attempt } from "./store";

const agent = navigator.userAgent;
const apple = /iPhone|iPad|iPod/.test(agent) || (/^Mac/.test(navigator.platform) && navigator.maxTouchPoints > 1);
const BROWSERS: [RegExp, string][] = [[/Edg/, "Edge"], [/OPR/, "Opera"], [/SamsungBrowser/, "Samsung Internet"], [/Firefox|FxiOS/, "Firefox"], [/Chrome|CriOS/, "Chrome"], [/Safari/, "Safari"]];
const SYSTEMS: [RegExp, string][] = [[/iPhone/, "iPhone"], [/iPad/, "iPad"], [/Android/, "Android"], [/Windows/, "Windows"], [/Mac/, "Mac"], [/CrOS/, "ChromeOS"], [/Linux/, "Linux"]];
const known = (all: [RegExp, string][]) => all.find(([is]) => is.test(agent))?.[1];
/** What its person finds it by among their devices, as far as it says itself. */
export const calledHere = () => [known(BROWSERS), apple && !/iPhone/.test(agent) ? "iPad" : known(SYSTEMS)].filter(Boolean).join(", ") || location.hostname;

/** Whether it can be told at all. An iPhone lets only what stands on its home screen be told. */
export function able(): "yes" | "no" | "homeFirst" | "refused" {
  if (sampled) return "yes";
  if (!("Notification" in window && "PushManager" in window && navigator.serviceWorker)) return apple && !matchMedia("(display-mode: standalone)").matches ? "homeFirst" : "no";
  return Notification.permission === "denied" ? "refused" : "yes";
}

/** The sample asks no browser and calls no push service. */
let pretended = false;
const worker = async () => (await navigator.serviceWorker?.getRegistration()) ?? null;
/** The address at which its maker's push service rings it, or null while it has none. */
export async function address(): Promise<string | null> {
  if (sampled) return pretended ? "https://push.example/sample" : null;
  return (await worker().then((w) => w?.pushManager?.getSubscription()).catch(() => null))?.endpoint ?? null;
}

const bytesOf = (key: string) => Uint8Array.from(atob(key.replaceAll("-", "+").replaceAll("_", "/")), (c) => c.charCodeAt(0));
/** Asks the person, by the browser's own question, and then the push service for an address. Only ever called from a press. */
export async function ring(key: string): Promise<{ address: string } | { why: "refused" | "left" | "failed" }> {
  if (sampled) { pretended = true; return { address: (await address())! }; }
  const said = await Notification.requestPermission();
  if (said !== "granted") return { why: said === "denied" ? "refused" : "left" };
  try {
    const push = (await worker())!.pushManager, asked = { userVisibleOnly: true, applicationServerKey: bytesOf(key) };
    // One made for another key pair stands in the way of a new one.
    const made = await push.subscribe(asked).catch(async () => { await (await push.getSubscription())?.unsubscribe(); return push.subscribe(asked); });
    await leaveWords();
    return { address: made.endpoint };
  } catch {
    return { why: "failed" };
  }
}

/** Its address is given back, so nothing that is sent to it rings here any more. */
export async function hush(): Promise<void> {
  pretended = false;
  if (sampled) return;
  await worker().then((w) => w?.pushManager?.getSubscription()).then((s) => s?.unsubscribe()).catch(() => {});
}

/** The worker cannot know which language was chosen here, so what every notice says is left for it (worker.js). */
export async function leaveWords(): Promise<void> {
  const words = JSON.stringify({ title: "Nora", body: t("notice.wrote") });
  await attempt(() => caches.open("notice").then((kept) => kept.put("/notice", new Response(words))), Promise.resolve()).catch(() => {});
}
