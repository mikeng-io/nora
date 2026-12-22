import createClient from "openapi-fetch";
import type { components, paths } from "./contract.gen";
import type { pendingPaths } from "./pending";
import { sampleFetch } from "./sample/fetch";

export type Schemas = components["schemas"];
export type ReadOutcome = Schemas["ReadOutcome"];

// Sample data answers until sign-in is wired; set VITE_NORA_DATA=api to call the door.
const useSample = import.meta.env.VITE_NORA_DATA !== "api";

export const api = createClient<paths & pendingPaths>({
  baseUrl: "",
  credentials: "same-origin",
  ...(useSample ? { fetch: sampleFetch } : {}),
});

/** The person is not signed in, or their session ended. */
export class SignedOut extends Error {}

/** Nora could not make the read; `when` says when she tried. */
export class Unavailable extends Error {
  constructor(readonly when?: string) {
    super("unavailable");
  }
}

type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };
/** Every page of a list, read one after another. */
export async function every<T, R extends { payload: Page<T> | null }>(page: (cursor: string | null) => Promise<R>): Promise<R> {
  let last = await page(null);
  const items = [...(last.payload?.items ?? [])];
  while (last.payload?.next_cursor) {
    last = await page(last.payload.next_cursor);
    items.push(...(last.payload?.items ?? []));
  }
  return last.payload ? { ...last, payload: { ...last.payload, items } } : last;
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
  const data = answer.data;
  if (!data || data.outcome === "unavailable") throw new Unavailable(data?.when);
  return data;
}
