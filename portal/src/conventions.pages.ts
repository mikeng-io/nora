// The pages of the sample that both checks of the conventions walk: conventions.test.ts and conventions.browser.ts.
import { readFileSync } from "node:fs";
import { join } from "node:path";

export const DESKTOP = 1440, PHONE = 390;
const read = (file: string) => readFileSync(join(import.meta.dirname, file), "utf8");

/** Where the Audit log is. It was called Activity. */
export const LOG = read("panel/names.ts").includes('"audit-log"') ? "/panel/audit-log" : "/panel/activity";
export const PASS = `${LOG}/pass-wake%3A${"1".padStart(64, "0")}`;
export const CHANGE = `${LOG}/change-${"1".padStart(32, "0")}`;

/** What a page keeps folded away is not in the document until it is opened, and is held to the conventions too. */
export const FOLDS = "main [data-slot=collapsible-trigger][aria-expanded=false]";

/** Each page with something of the sample's that only the drawn page shows. */
export const PAGES: [path: string, shows: string, address?: string][] = [
  ["/sign-in", "Someone in the group"], ["/sign-in/issuer/login", "Begin again"], ["/sign-in/issuer/code?device_challenge=sample", "your terminal shows", "/sign-in/issuer/code"], ["/sign-in/issuer/consent?consent_challenge=sample", "command line", "/sign-in/issuer/consent"], ["/sign-in/issuer/consent?consent_challenge=model", "outside model", "/sign-in/issuer/consent"], ["/set-up", "Make a passkey"], ["/privacy", "What Nora keeps"], ["/terms", "Last changed"],
  ["/", "Ask Theo"], ["/threads/thread-dinner", "Sunday hikers"], ["/circle", "Football"], ["/graph", "Football"], ["/people/person-theo", "Print night"], ["/rooms/room-hikers", "On Signal"], ["/pictures", "From posts"],
  ["/nora", "Talk with her"], ["/music", "Paper Boats"], ["/documents", "Boiler repair"], ["/documents?tab=files", "peak-trail", "/documents"], ["/documents/doc-boiler", "Print"], ["/files/file-trail", "182 kB"], ["/files/came-0", "96 kB"],
  ["/you", "What Nora believes"], ["/you?view=control", "What Nora believes", "/you"], ["/settings", "Light or dark"], ["/api", "Nora API"], ["/health", "WhatsApp"], ["/nowhere", "There is no page here"],
  ["/panel", "WhatsApp"], ["/panel/people", "Theo"], ["/panel/rooms", "Sunday hikers"], ["/panel/connections", "Telegram"], ["/panel/behaviour", "Effort"], [LOG, "Looked back"], [`${LOG}?outcome=failed`, "Failed", LOG],
  ["/panel/usage", "Tokens"], ["/panel/health", "WhatsApp"], ["/panel/instance", "Theo"], ["/panel/set-up", "Your own chat account"], ["/panel/rooms/new", "Add a room"], ["/panel/rooms/new-group", "Add a group"],
  ["/panel/people/person-theo", "Theo"], ["/panel/rooms/place-friends", "Sunday hikers"], ["/panel/rooms/room-hikers", "Signal"], ["/panel/connections/telegram", "Telegram"], ["/panel/behaviour/reasoning-effort", "Effort"],
  ["/panel/prices/hearer-2~3ebe14ab", "hearer/2"], ["/panel/set-up/own-account", "Your own chat account"], [PASS, "Step by step", `${LOG}/pass-*`], [CHANGE, "Medium", `${LOG}/change-*`],
];
/** What is not there says so as a page of its own. */
export const MISSING: typeof PAGES = [
  ["/threads/nowhere", "not there", "/threads/(not there)"], ["/people/nowhere", "not there", "/people/(not there)"], ["/rooms/nowhere", "not there", "/rooms/(not there)"],
  ["/documents/nowhere", "not there", "/documents/(not there)"], ["/files/nowhere", "not there", "/files/(not there)"], ["/panel/people/nowhere", "Who was given what", "/panel/people/(not there)"],
  ["/panel/rooms/nowhere", "no group or room", "/panel/rooms/(not there)"], [`${LOG}/nowhere`, "no such record", `${LOG}/(not there)`],
];
/** And what can't be read. Each of these shows the same as ever, having nothing to read or keeping what it has; every other says that it can't. */
const AS_EVER: Record<string, string> = { "/circle": "Can't check now", "/pictures": "There is no page here", "/documents": "All rooms", "/documents?tab=files": "All rooms", "/settings": "Light or dark", "/api": "another program" };
export const UNREAD: typeof PAGES = [...PAGES, ...MISSING].map(([path, shows, address]) => {
  const open = !path.startsWith("/panel") && /^\/(sign-in|set-up|privacy|terms|you|nowhere)\b/.test(path);
  return [path, AS_EVER[path] ?? (open ? shows : "can't be read"), address];
});
