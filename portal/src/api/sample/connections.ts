// The outside services of the sample's Nora. Every account, key and address here is invented, and what is typed into a field is looked at and forgotten.
import { attempt } from "../../shell/store";
import { demo } from "../demo";
import type { AcceptAccount, Connecting, Connection, Disconnect, GiveCredential, InstanceAction, LeaveConnecting, LinkAccount, Offer, PauseConnection, SignInThere, Standing } from "../panel";
import { ago, people } from "./common";
import { setupList, standing } from "./manage";
import { record } from "./record";
import { codeRows, seal } from "./relink";
import { announce, sampleState } from "./state";

const { you, theo } = people;
type Told = Omit<Connection, "revision" | "offers">;
const none = { account: null, bound: false, state: "not_set_up" as Standing, since: null, last_written_at: null, credential: null, at_host: false, lacks: [], jobs: [], asks: [] };
const way = (id: string, kind: Connection["kind"], name: string, of: Connection["way"], more: Partial<Told> = {}): Told => ({ ...none, id, kind, name, way: of, ...(of === "paste" && { asks: kind === "chat" || kind === "posts" ? ["token"] : ["key"] }), ...more });
const key = (hours: number, by: typeof you | null = you) => ({ since: ago(hours), by });

/** Those whose standing is told by how she is set up too take it from there, until they are changed here. */
const BASE: () => Told[] = () => {
  const told = new Map((setupList().payload?.items[0]?.connections ?? []).map((c) => [c.id as string, c]));
  const as = (id: string): Partial<Told> => { const c = told.get(id); return c ? { state: c.state === "off" ? "not_set_up" : c.state, since: c.since, last_written_at: c.last_message_at } : {}; };
  return [
    way("signal", "chat", "Signal", "scan", { account: "…5530", bound: true, ...as("signal") }), way("whatsapp", "chat", "WhatsApp", "scan", { account: "…5530", bound: true, ...as("whatsapp") }),
    way("discord", "chat", "Discord", "paste", { account: "Nora#0417", bound: true, credential: key(31), lacks: [{ what: "members", url: "https://discord.example/developers" }], ...as("discord") }),
    way("telegram", "chat", "Telegram", "paste", { account: "@nora_sample_bot", bound: true, credential: key(24 * 12), ...as("telegram") }), way("instagram", "chat", "Instagram", "host", as("instagram")),
    way("models", "models", "Example Models", "paste", { state: "connected", since: ago(24 * 31), credential: key(24 * 31), jobs: ["talking", "remembering", "looking"] }), way("models-2", "models", "Second Models", "paste"),
    way("voices", "models", "Example Voices", "paste", { state: "connected", since: ago(24 * 60), credential: key(24 * 60, null), at_host: true, jobs: ["listening", "speaking"] }),
    way("search", "search", "Example Search", "paste"), way("maps", "maps", "Example Maps", "paste", { state: "connected", since: ago(24 * 9), credential: key(24 * 9, theo), jobs: ["routes"] }),
    way("life360", "positions", "Life360", "sign_in", { account: "Friends", bound: true, credential: key(24 * 40), jobs: ["positions"], ...as("life360") }), way("drive", "files", "Example Drive", "sign_in"), way("threads", "posts", "Threads", "paste"),
  ];
};
/** What was made of one while the page is open, and how often it was changed. */
const changed = new Map<string, Partial<Told>>(), times = new Map<string, number>();
const holdsAll = () => { const at = standing.places().find((p) => p.parent === null && (p.kind as string) !== "unit"), held = (at?.actions ?? []) as string[]; return (["manage_members", "manage_grants", "delegate", "manage_settings", "manage_credentials"] satisfies (InstanceAction | string)[]).every((a) => held.includes(a)); };
function offered({ state, way: by, at_host, bound, kind }: Told): Offer[] {
  if (by === "host" || at_host) return [];
  // Whose phone or bot the first account is, only somebody chooses who holds everything.
  if (state === "not_set_up") return kind !== "chat" || bound || holdsAll() ? ["connect"] : [];
  return state === "paused" ? ["resume", "replace", "disconnect"] : ["replace", "pause", "disconnect"];
}
const all = (): Connection[] => BASE().map((c) => ({ ...c, ...changed.get(c.id) })).map((c) => ({ ...c, offers: offered(c), revision: `c${times.get(c.id) ?? 0}` }));
export const connections = () => ({ items: all(), complete: true });

function make(id: string, to: Partial<Told>) {
  changed.set(id, { ...changed.get(id), ...to });
  times.set(id, (times.get(id) ?? 0) + 1);
}

/* how one is made */

type Try = { id: string; subject: string; by: "paste" | "scan" | "sign_in"; ends: "well" | "turned_away" | "other_account" | "no_answer"; first: boolean; looks: number; key?: string; outcome: Connecting["outcome"]; state: Connecting["state"]; reason: Connecting["reason"]; account: string | null };
const tries = new Map<string, Try>();
/** The sample is forgotten when the browser goes to a provider, so this one try is kept for the way back. */
const AWAY = "nora.sample.away";
const ACCOUNTS: Record<string, string> = { telegram: "@nora_sample_bot", discord: "Nora#0417", threads: "@nora.sample", signal: "…5530", whatsapp: "…5530", life360: "Friends", drive: "nora@drive.example" };
const answer = (t: Try, more: Partial<Connecting> = {}): Connecting => ({ id: t.id, subject: t.subject, outcome: t.outcome, state: t.outcome === "pending" ? t.state : null, reason: t.reason, account: t.account, sealed: null, url: null, ...more });
const ended = (t: Try, reason: Connecting["reason"]) => Object.assign(t, { outcome: "rejected", state: null, reason });

/** What the sample's services make of what was typed: anything is taken but these words. */
const endsOf = (values: string[]): Try["ends"] => (values.some((v) => /wrong/i.test(v)) ? "turned_away" : values.some((v) => /other/i.test(v)) ? "other_account" : values.some((v) => /late/i.test(v)) ? "no_answer" : "well");
export function beginConnecting(op: { id: string } & (GiveCredential | LinkAccount | SignInThere)): Connecting {
  const at = all().find((c) => c.id === op.subject)!;
  const by = op.kind === "give_credential" ? "paste" : op.kind === "link_account" ? "scan" : "sign_in";
  const t: Try = { id: op.id, subject: op.subject, by, ends: op.kind === "give_credential" ? endsOf(Object.values(op.values)) : "well", first: !at.bound, looks: 0, ...(op.kind === "link_account" && { key: op.key }), outcome: "pending", state: by === "sign_in" ? "away" : "asked", reason: null, account: null };
  if (demo.meanwhile.get()) { demo.meanwhile.set(false); make(op.subject, { credential: at.credential && key(0, theo), since: ago(0) }); record("credential_replaced", op.subject, { by: theo }); announce("manage"); return answer(ended(t, "stale_revision")); }
  if (at.revision !== op.revision) return answer(ended(t, "stale_revision"));
  if ([...tries.values()].some((o) => o.subject === op.subject && o.outcome === "pending" && o.id !== op.id && o.looks > 0 && o.state !== "away")) return answer(ended(t, "waiting"));
  tries.set(t.id, t);
  if (by === "sign_in") attempt(() => sessionStorage.setItem(AWAY, JSON.stringify({ ...t, state: "trying" })), undefined);
  return answer(t, by === "sign_in" ? { url: `${location.origin}/panel/connections/${op.subject}` } : {});
}
function works(t: Try) {
  const { credential, state } = all().find((c) => c.id === t.subject)!;
  const lacks: Connection["lacks"] = t.subject === "discord" ? [{ what: "invite", url: "https://discord.example/invite/nora" }] : [];
  make(t.subject, { state: "connected", since: ago(0), account: t.account, bound: t.account !== null, credential: t.by === "scan" ? null : key(0), lacks, jobs: BASE().find((c) => c.id === t.subject)!.jobs });
  if (t.subject === "whatsapp") sampleState.linkedAgain = true;
  record(state === "not_set_up" ? "connected" : credential ? "credential_replaced" : "connected", t.subject);
  Object.assign(t, { outcome: "complete", state: null });
  attempt(() => sessionStorage.removeItem(AWAY), undefined);
  announce("manage");
}
/** One look of the page at what is under way. Each brings it a step further. */
export async function lookConnecting(id: string): Promise<Connecting | null> {
  if (!tries.has(id)) { const kept = attempt(() => JSON.parse(sessionStorage.getItem(AWAY) ?? "null") as Try | null, null); if (kept?.id === id) tries.set(id, kept); }
  const t = tries.get(id);
  if (!t) return null;
  if (t.outcome !== "pending" || t.state === "answered") return answer(t);
  const looks = t.looks++;
  if (t.by === "scan" && looks >= 1 && looks < 8) { t.state = "showing"; return answer(t, { sealed: await seal(codeRows(looks >> 2), { id, key: t.key! }) }); }
  if (t.by === "scan" && looks >= 8 && looks < 10) { t.state = "joining"; return answer(t); }
  if (looks < 2) { t.state = looks || t.by === "sign_in" ? "trying" : "asked"; return answer(t); }
  if (t.ends !== "well") { record("credential_replaced", t.subject, { outcome: "failed", reason: t.ends }); return answer(ended(t, t.ends)); }
  t.account = ACCOUNTS[t.subject] ?? null;
  if (t.first && t.account) t.state = "answered";
  else works(t);
  return answer(t);
}
export function changeConnection(op: AcceptAccount | LeaveConnecting | PauseConnection | Disconnect): { reason?: string | null } {
  if (op.kind === "accept_account" || op.kind === "leave_connecting") {
    const t = tries.get(op.trying);
    if (!t || t.outcome !== "pending") return { reason: "lapsed" };
    if (op.kind === "leave_connecting") { ended(t, "left"); return { reason: null }; }
    if (t.state !== "answered" || t.account !== op.account) return { reason: "stale_revision" };
    works(t);
    return { reason: null };
  }
  if (demo.meanwhile.get()) { demo.meanwhile.set(false); make(op.subject, { since: ago(0) }); announce("manage"); }
  const at = all().find((c) => c.id === op.subject)!;
  if (at.revision !== op.revision) return { reason: "stale_revision" };
  if (op.kind === "disconnect") { make(op.subject, { state: "not_set_up", since: null, credential: null, lacks: [], jobs: [] }); record("disconnected", op.subject); }
  else { make(op.subject, { state: op.kind === "pause_connection" ? "paused" : "connected", since: ago(0) }); record(op.kind === "pause_connection" ? "paused" : "resumed", op.subject); }
  return { reason: null };
}
