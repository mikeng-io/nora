// The set-up of the sample's Nora: which steps are done, one's first chat account, and a Nora who is new and has nothing yet, for whoever comes by the set-up link.
import { nowMs } from "../../now";
import { STEPS, type AwaitAccount, type Awaited, type ClaimAccount, type Claimed, type PutAside, type SetUpAsked, type SetUpOpen, type SetUpPasskey, type SetUpPasskeyAsked, type SetUpSessionAsked, type Step } from "../panel";
import type { Whole } from "../proposed";
import { connections, forgetConnections } from "./connections";
import { standing } from "./manage";
import { forgetChanges, record } from "./record";
import { holds, unsetAll } from "./settings";
import { announce, sampleState } from "./state";

const aside = new Set<Step["id"]>();
const works = (kind: "chat" | "models") => connections().items.some((c) => c.kind === kind && c.used && (c.state === "connected" || c.state === "needs_you"));
const DONE: Record<Step["id"], () => boolean> = {
  passkey: () => sampleState.proofs.some((p) => p.kind === "passkey"), model: () => !!holds("llm.provider") && !!holds("llm.model") && works("models"),
  group: () => standing.all.some((p) => p.kind === "unit" && !p.retired), account: () => works("chat"), own_account: () => sampleState.claimed,
  room: () => standing.all.some((p) => p.kind === "room" && !p.retired && !p.waiting), answer: () => !sampleState.anew || sampleState.answered,
};
export const steps = (): Whole<Step> => ({ complete: true, items: STEPS.map((id) => ({ id, state: DONE[id]() ? "done" : aside.has(id) ? "aside" : "open" })) });
export function putAside({ kind, subject }: PutAside) {
  if (kind === "put_aside_step") aside.add(subject);
  else aside.delete(subject);
  return { reason: null };
}

/* one's first chat account */

/** For how long she answers strangers, and how many wrong codes end that. */
const WAITS_MS = 10 * 60_000, TRIES = 3;
let waiting: { until: number; left: number } | null = null;
/** What she answers with in the sample; a few others stand for how it can go otherwise. */
const CODES: Record<string, Claimed> = { "7K2M-9QXD": { account: { platform: "telegram", name: "Ines", digits: "4127" } }, "TAKEN": { reason: "account_taken" }, "SHUT": { reason: "account_restricted" } };
export function awaitAccount(_: AwaitAccount): Awaited | { reason: string } {
  if (sampleState.claimed) return { reason: "not_allowed" };
  waiting = { until: nowMs() + WAITS_MS, left: TRIES };
  const URLS: Record<string, string> = { telegram: "https://t.me/nora_sample_bot" };
  return { until: new Date(waiting.until).toISOString(), reach: connections().items.filter((c) => c.kind === "chat" && c.state === "connected").map(({ id, account }) => ({ platform: id, account: account ?? "Nora", url: URLS[id] ?? null })) };
}
export function claimAccount({ code, confirmed }: ClaimAccount): Claimed {
  if (!waiting || waiting.until < nowMs()) return { reason: "not_waiting" };
  const known = CODES[code.trim().toUpperCase()];
  if (!known) { if (--waiting.left <= 0) waiting = null; return { reason: waiting ? "no_such_code" : "not_waiting" }; }
  if (known.reason) return known;
  if (!confirmed) return { ...known, reason: "account_unconfirmed" };
  waiting = null;
  sampleState.claimed = true;
  announce("you");
  return { reason: null, ...known };
}

/* the set-up link */

/** Every link opens her but these. `late`: somebody else is first while the passkey is made. */
const shut: Record<string, number> = { used: 401, unread: 503 };
type Answer = { status: number; body: object };
const no = (status: number): Answer => ({ status, body: { error: "refused" } });
export const openLink = ({ secret }: SetUpAsked): Answer => (shut[secret] ? no(shut[secret]!) : { status: 200, body: { name: "Nora" } satisfies SetUpOpen });
export const askPasskey = ({ secret }: SetUpPasskeyAsked, options: Record<string, unknown>): Answer => (shut[secret] ? no(shut[secret]!) : { status: 200, body: { ceremony: "ceremony-first", options } satisfies SetUpPasskey });
/** Nobody but this person is there from now on, and nothing else yet. */
export function beginSession({ secret }: SetUpSessionAsked): Answer {
  if (secret === "late") return no(409);
  if (shut[secret]) return no(shut[secret]!);
  Object.assign(sampleState, { anew: true, answered: false, claimed: false, signedInAgain: true });
  standing.empty();
  forgetConnections();
  unsetAll();
  forgetChanges();
  record("manager_given", "person-you", { name: "Ines", by: null });
  return { status: 200, body: {} };
}
