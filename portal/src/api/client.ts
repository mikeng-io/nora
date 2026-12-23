import createClient from "openapi-fetch";
import type { components, paths } from "./contract.gen";
import { sampled } from "./demo";
import type { Act, ProofStep } from "./proposed";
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
const patient = (request: Request) => fetch(request, { signal: AbortSignal.any([request.signal, AbortSignal.timeout(PATIENCE)]) });

export const api = createClient<paths>({
  baseUrl: location.origin,
  credentials: "same-origin",
  fetch: sampled ? sampleFetch : patient,
});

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

type Answer<T> = { data?: T; error?: unknown; response: Response };

/** A read that answered ok or nothing found; unavailable and signed out are thrown. */
export async function read<T extends { outcome: ReadOutcome; when: string }>(
  call: Promise<Answer<T>>,
): Promise<T> {
  let answer: Answer<T>;
  try {
    answer = await call;
  } catch {
    throw new Unavailable();
  }
  if (answer.response.status === 401) throw new SignedOut();
  if (answer.response.status === 400) throw new Refused();
  const data = answer.data;
  // She answers that she cannot tell with a failed status, so what she says of it arrives as the error.
  if (!data || data.outcome === "unavailable") throw new Unavailable((data ?? (answer.error as Partial<T> | undefined))?.when);
  return data;
}

/** What became of an operation. Whatever is neither done nor refused may still have happened, so it is said as unanswered. */
export async function acted(call: Promise<Answer<{ outcome: Schemas["OperationOutcome"] }>>): Promise<Act> {
  const { data, error, response } = await call;
  if (response.status === 401 || (error as { error?: string } | undefined)?.error === "different_person") throw new SignedOut();
  const refused = error as { error?: string; step?: ProofStep } | undefined;
  if (refused?.error === "fresh_proof_required") return { outcome: "denied", reason: "needs_proof", ...(refused.step && { step: refused.step }) };
  // One she could not read was never taken, and the same again would not be either.
  const outcome = response.status === 400 || response.status === 413 ? "rejected" : data?.outcome;
  return { outcome: outcome === "complete" || outcome === "denied" || outcome === "rejected" ? outcome : "unavailable" };
}
