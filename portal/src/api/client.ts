import createClient from "openapi-fetch";
import type { components, paths } from "./contract.gen";
import { sampled } from "./demo";
import { askedEarly } from "./early";
import type { Act } from "./types";
import { sampleFetch } from "./sample/fetch";

export type Schemas = components["schemas"];
export type ReadOutcome = Schemas["ReadOutcome"];
export type ThreadItem = Schemas["ThreadItem"];
export type ThreadDetail = Schemas["ThreadDetail"];
export type ThreadRow = Schemas["ThreadRow"];
export type ThreadClosed = Schemas["ThreadClosed"];
export type ThreadDeed = Schemas["ThreadDeed"];

/** How long an answer may take. One that never comes must not hold up what waits behind it. */
const PATIENCE = 20_000;
const patient = (request: Request) => askedEarly(request)?.catch(() => asking(request)) ?? asking(request);
/** Anything given beside a request undoes what it says of the referrer, so that is said again. */
const asking = (request: Request) => fetch(request, { referrerPolicy: request.referrerPolicy, signal: AbortSignal.any([request.signal, AbortSignal.timeout(PATIENCE)]) });

export const api = createClient<paths>({
  baseUrl: location.origin,
  credentials: "same-origin",
  fetch: sampled ? sampleFetch : patient,
});

/** Hands Nora what the issuer asks through the browser, and what the person says to it. The contract holds no path for it: it is the issuer's question, and
    no client's. `to` is where the browser goes next, `said` all of her answer; no status is no answer. */
export async function handOver(step: "login" | "consent" | "code" | "decision", asked: { challenge: string } & Record<string, unknown>): Promise<{ status?: number; to?: unknown; said?: unknown }> {
  const request = new Request(`${location.origin}/v1/sign-in/issuer/${step}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(asked) });
  try {
    const answer = await (sampled ? sampleFetch : patient)(request), said: unknown = await answer.json();
    return { status: answer.status, to: (said as { redirect_to?: unknown }).redirect_to, said };
  } catch {
    return {};
  }
}

/** The person is not signed in, their session ended, or somebody else is signed in by now. */
export class SignedOut extends Error {}

/** Nora could not make the read; `when` says when she tried. */
export class Unavailable extends Error {
  constructor(readonly when?: string) {
    super("unavailable");
  }
}

/** No route serves it yet, so asking again would not help. */
export class Unserved extends Unavailable {}

/** She let the longest wait pass. Whoever asked has waited long enough, so it is not made again by itself. */
export class Late extends Unavailable {}

/** Nora refused the question itself, such as a place in a list that is gone. The same again would be refused again. */
export class Refused extends Unavailable {}

type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };
/** Every page of a list, read one after another; it is as complete as the least complete of them. */
export async function every<T, R extends { payload: Page<T> | null }>(page: (cursor: string | null) => Promise<R>): Promise<R> {
  let last = await page(null);
  const items = [...(last.payload?.items ?? [])];
  let complete = last.payload?.complete !== false;
  while (last.payload?.next_cursor) {
    last = await page(last.payload.next_cursor);
    items.push(...(last.payload?.items ?? []));
    complete &&= last.payload?.complete !== false;
  }
  return last.payload ? { ...last, payload: { ...last.payload, items, complete } } : last;
}

/** How many pages one asking reads at most, so that a long list with little in it is never asked for without end. */
export const AT_ONCE = 8;
/** Pages of a list from a place on, one after another, until there are `enough` rows or the list ends. A page may be short or empty and not be the last, so the place it stopped at is given with the rows. */
export async function some<T, R extends { payload: Page<T> | null }>(from: string | null, enough: number, page: (cursor: string | null) => Promise<R>): Promise<R> {
  const been = new Set([from]), items: T[] = [];
  let next = from, complete = true;
  for (let asked = 1; ; asked++) {
    const last = await page(next);
    if (!last.payload) return last;
    items.push(...last.payload.items);
    complete &&= last.payload.complete;
    next = last.payload.next_cursor;
    // A place it was at already leads round and round, so the rest is out of reach.
    if (next !== null && been.has(next)) { next = null; complete = false; }
    if (next === null || items.length >= enough || asked === AT_ONCE) return { ...last, payload: { ...last.payload, items, complete, next_cursor: next } };
    been.add(next);
  }
}

type Answer<T> = { data?: T; error?: unknown; response: Response };

/** A read that answered ok or nothing found; unavailable and signed out are thrown. */
export async function read<T extends { outcome: ReadOutcome; when: string }>(
  call: Promise<Answer<T>>,
): Promise<T> {
  let answer: Answer<T>;
  try {
    answer = await call;
  } catch (e) {
    throw (e as Error | null)?.name === "TimeoutError" ? new Late() : new Unavailable();
  }
  if (answer.response.status === 401) throw new SignedOut();
  if (answer.response.status === 400) throw new Refused();
  // What is not there, or not for them, is answered with nothing found. This is a Nora without the route.
  if (answer.response.status === 404 && (answer.error as { error?: string } | undefined)?.error === "not_found") throw new Unserved();
  const data = answer.data;
  // She answers that she cannot tell with a failed status, so what she says of it arrives as the error.
  if (!data || data.outcome === "unavailable") throw new Unavailable((data ?? (answer.error as Partial<T> | undefined))?.when);
  return data;
}

/** How an operation can end so that sending it again changes nothing. What Nora does not offer was not done either. */
const ENDS: Partial<Record<Schemas["OperationOutcome"], Act["outcome"]>> = { complete: "complete", incomplete: "incomplete", denied: "denied", rejected: "rejected", unsupported: "rejected" };

/** That fresh proof is wanted first, and each way of giving it that would do for this person here; null where a refusal says something else. */
export function needsProof(error: unknown): Act | null {
  const { error: why, step, steps, reason } = (error ?? {}) as { error?: string; reason?: string } & Pick<Act, "step" | "steps">;
  return why === "fresh_proof_required" ? { outcome: "denied", reason: "needs_proof", ...(step && { step }), ...(steps && { steps }), ...(reason === "set_up_at_host" && { atHost: true }) } : null;
}

/** Whether it is known how an operation ended. Until then the same is asked again as the very same one, and from then on as a new one: Nora would answer the same with what she wrote down of it. */
export const known = (came: Act & { payload?: object }) => came.outcome !== "unavailable" || (came.payload as { outcome?: string } | undefined)?.outcome === "unavailable";

/** What became of an operation, why, and what Nora says of it. Whatever has not ended may still have happened, so it is said as unanswered. */
export async function acted<P extends object>(call: Promise<Answer<{ outcome: Schemas["OperationOutcome"]; payload?: P | null; when?: string }>>): Promise<Act & { payload?: P }> {
  const { data, error, response } = await call;
  if (response.status === 401 || (error as { error?: string } | undefined)?.error === "different_person") throw new SignedOut();
  const unproven = needsProof(error);
  if (unproven) return unproven;
  // One she could not read was never taken, and the same again would not be either.
  const outcome = response.status === 400 || response.status === 413 ? "rejected" : data && ENDS[data.outcome];
  if (!outcome) {
    // One that she has taken note of can be asked after by its id. And where what she wrote down of it says that it was not attempted, that is how it ended (`known`).
    const payload = (data ?? (error as { payload?: P | null } | undefined))?.payload;
    return { outcome: "unavailable", ...(payload && (data?.outcome === "pending" || (payload as { outcome?: string }).outcome === "unavailable") && { payload }) };
  }
  const payload = data?.payload, reason = (payload as { reason?: string | null } | null | undefined)?.reason;
  return { outcome, ...(reason && { reason }), ...(payload && { payload }), ...(data?.when && { when: data.when }) };
}
