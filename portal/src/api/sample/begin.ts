// The set-up of the sample's Nora: which steps are done, one's first chat account, and a Nora who is new and has nothing yet, for whoever comes by the set-up link.
import { nowMs } from "../../now";
import type { Schemas } from "../client";
import type { AwaitAccount, CameFrom, ClaimAccount, OfFirst, PutAside, Step } from "../panel";
import type { Whole } from "../proposed";
import { connections, forgetConnections } from "./connections";
import { standing } from "./manage";
import { forgetChanges, record } from "./record";
import { unsetAll } from "./settings";
import { announce, sampleState } from "./state";

const aside = new Set<Step["id"]>();
const works = (kind: "chat" | "models") => connections().items.some((c) => c.kind === kind && c.used && (c.state === "connected" || c.state === "needs_you"));
/** In their order: what isn't possible while each is left. */
export const KEEPS: Record<Step["id"], Step["keeps"]> = {
  passkey: ["signing_in_without_a_chat"], model: ["answering"], second_model: ["keeping_what_has_to_be_checked"], group: ["talking_here", "adding_rooms"], account: ["private_chats", "claiming_an_account", "group_chats"],
  own_account: ["being_known_in_chats"], room: ["group_chats"], answer: [],
};
const DONE: Record<Step["id"], () => boolean> = {
  passkey: () => sampleState.proofs.some((p) => p.kind === "passkey"), model: () => !sampleState.lacksModel && works("models"),
  second_model: () => !sampleState.lacksModel, group: () => standing.all.some((p) => p.kind === "unit" && !p.retired), account: () => works("chat"), own_account: () => sampleState.claimed,
  room: () => standing.all.some((p) => p.kind === "room" && !p.retired && !p.waiting), answer: () => !sampleState.anew || sampleState.answered,
};
export const steps = (): Whole<Step> => ({ complete: true, items: (Object.keys(KEEPS) as Step["id"][]).map((id) => { const done = DONE[id](); return { id, state: done ? "done" : aside.has(id) ? "aside" : "open", keeps: done ? [] : KEEPS[id], at_host: id === "second_model" }; }) });
export function putAside({ kind, subject }: PutAside) {
  if (kind === "put_aside_step") aside.add(subject);
  else aside.delete(subject);
  return { reason: null };
}

/* one's first chat account */

/** How many wrong codes end it. */
const WRONG = 5;
/** She answers for a quarter of an hour. The sample's time runs fast at first, so here it is as long as for a link code. */
const WAITS_MS = 3 * 3_600_000;
let waiting: { id: string; until: number; left: number } | null = null;
const told = (platform: string, name: string | null, digits: string | null): CameFrom => ({ platform, name, digits });
/** What she answers with in the sample; the others stand for how it can go otherwise. */
const CODES: Record<string, { account: CameFrom; reason?: OfFirst["reason"] }> = {
  "7K2M9QXD4TBH": { account: told("telegram", "Ines", null) }, "S1GN": { account: told("signal", "Ines", "4127") }, "BARE": { account: told("signal", null, null) },
  "TAKEN": { account: told("whatsapp", "Ines", "0932"), reason: "account_taken" }, "SHUT": { account: told("signal", "Ines", "4127"), reason: "account_restricted" },
  "TW1CE": { account: told("signal", "Ines", "4127"), reason: "account_unproven" }, "TW1CETHERE": { account: told("instagram", "ines.k", null), reason: "account_unproven" },
};
/** As she reads one, however its letters were typed. */
const read = (code: string) => code.toUpperCase().replace(/[- ]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
const lasts = () => !!waiting && waiting.until > nowMs();
type Answered = Partial<OfFirst>;
/** Asked anew, an earlier wait is over. The same one asked again begins nothing. */
export function awaitAccount({ id }: AwaitAccount & { id: string }): Answered {
  if (begun.has(id)) return waiting?.id === id && lasts() ? where() : { until: null, reach: null, makes_codes: null };
  if (sampleState.claimed) return { reason: "account_held" };
  begun.add(id);
  waiting = { id, until: nowMs() + WAITS_MS, left: WRONG };
  return where();
}
const begun = new Set<string>();
/** What opens a chat with her, by platform. */
const HERS: Record<string, string> = { signal: "+15550195530", whatsapp: "+15550195530", telegram: "nora_sample_bot", discord: "Nora", instagram: "nora.sample" };
/** She says it once for each wait, and of WhatsApp she can't at first. */
const where = (): Answered => ({ until: new Date(waiting!.until).toISOString(), makes_codes: true, reach: connections().items.filter((c) => c.kind === "chat" && c.state === "connected").map(({ id }) => ({ platform: id, account: id === "whatsapp" && begun.size === 1 ? null : HERS[id]! })) });
export function claimAccount({ code, confirmed }: ClaimAccount): Answered {
  if (!lasts()) return { reason: "not_waiting" };
  const known = CODES[read(code)];
  if (!known) { if (--waiting!.left <= 0) waiting = null; return { reason: waiting ? "no_such_code" : "not_waiting" }; }
  if (known.reason) return known;
  if (!confirmed) return { ...known, reason: "account_unconfirmed" };
  waiting = null;
  sampleState.claimed = true;
  sampleState.first = known.account;
  announce("you");
  return known;
}

/* the set-up link */

/** Every link opens her but these. At its last step alone: `late`, somebody else is first; `taken-not`, the first passkey isn't taken; `lost`, it goes through and the answer never comes. */
const shut = new Map([["used", 401], ["unread", 503]]);
type Answer = { status: number; body: object };
const SAYS: Record<number, string> = { 401: "unauthorized", 403: "refused", 409: "another_was_first", 503: "unavailable" };
const no = (status: number): Answer => ({ status, body: { error: SAYS[status] } });
export const openLink = ({ secret }: Schemas["sign_in.set-up.request"]): Answer => (shut.has(secret) ? no(shut.get(secret)!) : { status: 200, body: { name: "Nora" } satisfies Schemas["sign_in.set-up.response"] });
export const askPasskey = ({ secret }: Schemas["sign_in.set-up-passkey.request"], options: Record<string, unknown>): Answer => (shut.has(secret) ? no(shut.get(secret)!) : { status: 200, body: { ceremony: "ceremony-first", options } satisfies Schemas["sign_in.set-up-passkey.response"] });
/** What the last step answers once in place of what is done. */
const once = new Map([["taken-not", 403], ["lost", 503]]);
/** Nobody but this person is there from now on, and nothing else yet. */
export function beginSession({ secret }: Schemas["sign_in.set-up-session.request"]): Answer {
  const first = once.get(secret);
  once.delete(secret);
  if (first === 503) shut.set(secret, 401);
  if (first) return no(first);
  if (secret === "late") return no(409);
  if (shut.has(secret)) return no(shut.get(secret)!);
  Object.assign(sampleState, { anew: true, answered: false, claimed: false, first: null, lacksModel: true, signedInAgain: true });
  standing.empty();
  forgetConnections();
  unsetAll();
  forgetChanges();
  record("manager_given", "person-you", { name: "Ines", by: null });
  return { status: 200, body: { expires_at: new Date(Date.now() + 14 * 86_400_000).toISOString() } satisfies Schemas["sign_in.set-up-session.response"] };
}
