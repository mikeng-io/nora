// The outside services of the sample's Nora. Every account, key and address here is invented, and what is typed into a field is looked at and forgotten.
import { holdsEverything } from "../../manage/access";
import { attempt } from "../../shell/store";
import { befalls } from "../demo";
import type { AcceptAccount, Connecting, Connection, Disconnect, GiveCredential, LeaveConnecting, LinkAccount, Offer, PauseConnection, SignInThere, Standing } from "../panel";
import { ago, people } from "./common";
import { healthList } from "./health";
import { setupList, standing } from "./manage";
import { record } from "./record";
import { codeRows, seal } from "./relink";
import { holds } from "./settings";
import { announce, sampleState } from "./state";

const { you, theo } = people;
type Told = Omit<Connection, "revision" | "offers" | "trying" | "being_tried">;
const none = { account: null, bound: false, state: "not_set_up" as Standing, since: null, last_written_at: null, credential: null, used: true, at_host: false, asks: [], reason: null, health_part: null };
const way = (id: string, kind: Connection["kind"], name: string, of: Connection["way"], more: Partial<Told> = {}): Told => ({ ...none, id, kind, name, way: of, ...(of === "paste" && { asks: kind === "chat" || kind === "posts" ? ["token"] : ["key"] }), ...more });
const given = (hours: number, by: typeof you | null = you) => ({ since: ago(hours), by }), HELD = { since: null, by: null };

const searches = (id: string) => holds("search.enabled") === true && holds("search.provider") === id;
/** Those whose standing is told by how she is set up too take it from there, until they are changed here. */
const BASE: () => Told[] = () => {
  const told = new Map((setupList().payload?.items[0]?.connections ?? []).map((c) => [c.id as string, c]));
  const as = (id: string): Partial<Told> => { const c = told.get(id); return c ? { state: c.state === "off" ? "not_set_up" : c.state === "partly" ? "connected" : c.state, since: c.since, last_written_at: c.last_message_at } : {}; };
  return [
    way("telegram", "chat", "Telegram", "paste", { account: "@nora_sample_bot", bound: true, credential: given(24 * 12), ...as("telegram") }),
    way("discord", "chat", "Discord", "paste", { account: "Nora#0417", bound: true, credential: given(31), lacks: [{ what: "members", url: "https://discord.example/developers" }], ...as("discord") }),
    way("whatsapp", "chat", "WhatsApp", "scan", { account: "… 5530", bound: true, ...as("whatsapp") }), way("signal", "chat", "Signal", "scan", { account: "… 5530", bound: true, ...as("signal") }),
    way("instagram", "chat", "Instagram", "host", { at_host: true, credential: HELD, bound: true, ...as("instagram") }),
    way("models.openrouter", "models", "openrouter", "paste", { used: holds("llm.provider") === "openrouter", state: "connected", since: ago(24 * 31), credential: given(24 * 31) }), way("models.anthropic", "models", "anthropic", "paste", { used: holds("llm.provider") === "anthropic" }),
    way("tavily", "search", "Tavily", "paste", { used: searches("tavily"), state: "unwatched", credential: HELD, at_host: true }), way("exa", "search", "Exa", "paste", { used: searches("exa") }),
    way("google_maps", "maps", "Google Maps", "paste", { state: "connected", since: ago(24 * 9), credential: given(24 * 9, theo) }),
    way("life360", "positions", "Life360", "sign_in", { account: "Friends", bound: true, credential: given(24 * 40), ...as("life360") }), way("threads", "posts", "Threads", "paste"),
  ];
};
/** What was made of one while the page is open, and how often it was changed. */
const changed = new Map<string, Partial<Told>>(), times = new Map<string, number>();
/** Whether they hold all that may be given on the instance, which a first account asks for. */
const holdsAll = () => holdsEverything(standing.places());

/* how one is made */

type Try = { id: string; subject: string; /** Whose try it is. */ who: string; by: "paste" | "scan" | "sign_in"; ends: "well" | "turned_away" | "other_account" | "no_answer"; first: boolean; looks: number; key?: string; outcome: Connecting["outcome"]; state: Connecting["state"]; reason: Connecting["reason"]; account: string | null };
const tries = new Map<string, Try>();
/** The sample is forgotten when the browser goes to a provider, so this one try is kept for the way back. */
const AWAY = "nora.sample.away";
const back = attempt(() => JSON.parse(sessionStorage.getItem(AWAY) ?? "null") as Try | null, null);
if (back) tries.set(back.id, back);
const going = (subject: string) => [...tries.values()].find((t) => t.subject === subject && t.outcome === "pending");
const ACCOUNTS: Record<string, string> = { telegram: "@nora_sample_bot", discord: "Nora#0417", threads: "@nora.sample", signal: "… 5530", whatsapp: "… 5530", life360: "Friends" };
/** Whether they may go on with it or leave it: whoever may manage her connections, and of a first account whoever holds everything. */
const goesOn = (t: Try) => holdsAll() || !t.first, mine = (t: Try) => t.who === you.id;
const answer = (t: Try, more: Partial<Connecting> = {}): Connecting => ({ id: t.id, subject: t.subject, outcome: t.outcome, state: t.outcome === "pending" ? t.state : null, reason: t.reason, account: t.account, sealed: null, url: null, ...more });
const ended = (t: Try, reason: Connecting["reason"]) => Object.assign(t, { outcome: "rejected", state: null, reason });

function offered({ id, state, way: by, at_host, bound, kind, credential }: Told): Offer[] {
  if (by === "host" || at_host) return [];
  const has = !!credential || (by === "scan" && state !== "not_set_up"), first = (kind === "chat" || kind === "posts") && !bound;
  // One is tried at a time. Whose phone or bot the first account is, only somebody chooses who holds everything.
  const gives: Offer[] = !going(id) && (!first || holdsAll()) ? [has ? "replace" : "connect"] : [];
  return has ? [...gives, state === "paused" ? "resume" : "pause", "disconnect"] : gives;
}
/** What tells one state of a connection from the next, as Nora makes it: 32 letters that say nothing. */
const digest = (of: string) => [1, 2, 3, 4].map((n) => [...of].reduce((h, c) => Math.imul(h ^ c.charCodeAt(0), 16_777_619), 2_166_136_261 * n).toString(16).replace("-", "").padStart(8, "0")).join("");
/** Of the providers of models those that she uses stand first, as Nora tells them. */
const inOrder = (told: Told[]) => { const models = told.filter((c) => c.kind === "models"), at = told.indexOf(models[0]!); return [...told.slice(0, at), ...models.sort((a, b) => Number(b.used) - Number(a.used)), ...told.slice(at + models.length)]; };
/** The part of her health that tells of one: whether her model answers is told of the provider that she uses. */
const partOf = ({ id, kind, used }: Told) => (kind === "chat" ? `platform.${id}` : kind === "positions" ? "positions" : kind === "models" && used ? "model" : null);
const all = (): Connection[] => { const parts = healthList().payload!.items; return inOrder(BASE().map((c) => ({ ...c, ...changed.get(c.id) }))).map((c) => {
  const on = going(c.id), state = on && c.state === "not_set_up" ? (on.state === "answered" ? "waiting" : "connecting") : c.state;
  const part = parts.find((x) => x.id === partOf(c)), reason = state === "needs_you" || state === "not_working" ? (part?.reason ?? null) : null;
  return { ...c, state, reason, health_part: part?.id ?? null, offers: offered(c), being_tried: !!on, trying: on && (mine(on) || goesOn(on)) ? on.id : null, revision: digest(`${c.id} ${times.get(c.id) ?? 0}`) };
}); };
export const connections = () => ({ items: all(), complete: true });

function make(id: string, to: Partial<Told>) {
  changed.set(id, { ...changed.get(id), ...to });
  times.set(id, (times.get(id) ?? 0) + 1);
}
/** As it is before anything was connected. */
export function forgetConnections() {
  for (const { id } of BASE()) if (id !== "instagram") make(id, { account: null, bound: false, state: "not_set_up", since: null, last_written_at: null, credential: null, at_host: false, lacks: [] });
  make("instagram", { account: null, bound: false, state: "not_set_up", since: null, last_written_at: null, credential: null });
}
/** What the sample's services make of what was typed: anything is taken but these words. */
const endsOf = (values: string[]): Try["ends"] => (values.some((v) => /wrong/i.test(v)) ? "turned_away" : values.some((v) => /other/i.test(v)) ? "other_account" : values.some((v) => /late/i.test(v)) ? "no_answer" : "well");
export function beginConnecting(op: { id: string } & (GiveCredential | LinkAccount | SignInThere), who = you.id): Connecting {
  const at = all().find((c) => c.id === op.subject)!;
  const by = op.kind === "give_credential" ? "paste" : op.kind === "link_account" ? "scan" : "sign_in";
  const t: Try = { id: op.id, subject: op.subject, who, by, ends: op.kind === "give_credential" ? endsOf(Object.values(op.values)) : "well", first: !at.bound, looks: 0, ...(op.kind === "link_account" && { key: op.key }), outcome: "pending", state: by === "sign_in" ? "away" : "asked", reason: null, account: null };
  if (befalls("first")) { make(op.subject, { credential: at.credential && given(0, theo), since: ago(0) }); record("credential_replaced", op.subject, { name: at.name, by: theo }); announce("manage"); return answer(ended(t, "stale_revision")); }
  if (at.revision !== op.revision) return answer(ended(t, "stale_revision"));
  if (going(op.subject)) return answer(ended(t, "waiting"));
  tries.set(t.id, t);
  if (by === "sign_in") attempt(() => sessionStorage.setItem(AWAY, JSON.stringify({ ...t, state: "trying" })), undefined);
  announce("manage");
  return answer(t, by === "sign_in" ? { url: `${location.origin}/panel/connections/${op.subject}` } : {});
}
const forgotten = () => attempt(() => sessionStorage.removeItem(AWAY), undefined);
function works(t: Try) {
  const { credential, state, name } = all().find((c) => c.id === t.subject)!;
  Object.assign(t, { outcome: "complete", state: null });
  make(t.subject, { state: "connected", since: ago(0), account: t.account, bound: t.account !== null, credential: t.by === "scan" ? null : given(0), lacks: t.subject === "discord" ? [{ what: "invite", url: "https://discord.example/invite/nora" }] : [] });
  if (t.subject === "whatsapp") sampleState.linkedAgain = true;
  record(state === "not_set_up" || !credential ? "connected" : "credential_replaced", t.subject, { name });
  forgotten();
  announce("manage");
}
/** One look of the page at what is under way. Each brings it a step further. What somebody else tried is told only while it runs and to who may go on with it, and its account while it waits for a yes that is theirs to give. */
export async function lookConnecting(id: string): Promise<Connecting | null> {
  const t = tries.get(id), is = t ? await stepped(t) : null;
  if (!t || !is || mine(t)) return is;
  return is.outcome !== "pending" || !goesOn(t) ? null : { ...is, account: is.state === "answered" && holdsAll() ? is.account : null };
}
async function stepped(t: Try): Promise<Connecting> {
  const { id } = t;
  if (t.outcome !== "pending" || t.state === "answered") return answer(t);
  const looks = t.looks++;
  if (t.by === "scan" && looks >= 1 && looks < 8) { t.state = "showing"; return answer(t, { sealed: await seal(codeRows(looks >> 2), { id, key: t.key! }) }); }
  if (t.by === "scan" && looks >= 8 && looks < 10) { t.state = "joining"; return answer(t); }
  if (looks < 2) { t.state = looks || t.by === "sign_in" ? "trying" : "asked"; return answer(t); }
  if (t.ends !== "well") { record("credential_replaced", t.subject, { name: all().find((c) => c.id === t.subject)!.name, outcome: "failed", reason: t.ends }); if (t.ends === "other_account") t.account = "@another_bot"; ended(t, t.ends); forgotten(); announce("manage"); return answer(t); }
  t.account = ACCOUNTS[t.subject] ?? null;
  if (t.first && t.account) { t.state = "answered"; announce("manage"); }
  else works(t);
  return answer(t);
}
export function changeConnection(op: AcceptAccount | LeaveConnecting | PauseConnection | Disconnect): { reason?: Connecting["reason"] } {
  if (op.kind === "accept_account" || op.kind === "leave_connecting") {
    const t = tries.get(op.trying);
    if (t?.outcome !== "pending") return { reason: "no_such_attempt" };
    if (op.kind === "leave_connecting") { ended(t, "left"); forgotten(); return { reason: null }; }
    if (t.state !== "answered" || t.account !== op.account) return { reason: "no_such_attempt" };
    works(t);
    return { reason: null };
  }
  if (befalls("first")) { make(op.subject, { since: ago(0) }); announce("manage"); }
  const at = all().find((c) => c.id === op.subject)!;
  if (at.revision !== op.revision) return { reason: "stale_revision" };
  if (!at.offers.includes(op.kind === "disconnect" ? "disconnect" : op.kind === "pause_connection" ? "pause" : "resume")) return { reason: "not_connected" };
  if (op.kind === "disconnect") { make(op.subject, { state: "not_set_up", since: null, credential: null, lacks: [] }); record("disconnected", op.subject, { name: at.name }); }
  else { make(op.subject, { state: op.kind === "pause_connection" ? "paused" : "connected", since: ago(0) }); record(op.kind === "pause_connection" ? "paused" : "resumed", op.subject, { name: at.name }); }
  return { reason: null };
}
