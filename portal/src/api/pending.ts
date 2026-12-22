// Routes still in review, typed as their pull request's contract document declares them.
// When one merges, `npm run contract` brings it into contract.gen.ts and its block here goes.

// Fields with a default are required, as openapi-typescript renders them.
type Envelope<T> = {
  outcome: "ok" | "nothing_found" | "unavailable";
  when: string;
  from: { source: string; complete: boolean; failed?: string[] };
  scope: { kind: "installation" | "self" } | null;
  trace: string | null;
  payload: T | null;
};

type Page<T> = { items: T[]; order: string; complete: boolean; next_cursor: string | null };

// Graph threads: GET /v1/graph/threads and one thread by its address.
export type ThreadPerson = { id: string; name: string };

export type ThreadItem = {
  id: string;
  unit: string;
  kind: "intention" | "situation";
  state: "open" | "settled";
  text: string | null;
  people: ThreadPerson[];
  changed_at: string;
  asserted_at: string | null;
  next_delivery_at: string | null;
  items_since: number | null;
  reasoning: string | null;
};

export type ThreadRow = {
  text: string | null;
  by: ThreadPerson | null;
  at: string | null;
  part: string | null;
  state: "current" | "disputed" | "retired" | null;
  reasoning: string | null;
  items_since: number | null;
};

export type ThreadNext = {
  text: string | null;
  people: ThreadPerson[];
  next_delivery_at: string | null;
};

export type ThreadClosed = {
  kind: "closed";
  text: string | null;
  ending: string | null;
  ended_at: string | null;
  closed_by: ThreadRow | null;
};

export type ThreadDeed = {
  kind: "deed";
  text: string | null;
  outcome: string | null;
  at: string | null;
  incomplete: boolean;
};

export type ThreadDetail = ThreadItem & {
  rests_on: ThreadRow[];
  next: ThreadNext[];
  happened: (ThreadClosed | ThreadDeed)[];
};

export type ThreadsListEnvelope = Envelope<Page<ThreadItem>>;
export type ThreadEnvelope = Envelope<ThreadDetail>;

type Get<Parameters, Body> = {
  parameters: Parameters & { header?: never; cookie?: never };
  requestBody?: never;
  responses: {
    200: { headers: Record<string, unknown>; content: { "application/json": Body } };
  };
};

type NoMethods = {
  put?: never; post?: never; delete?: never; options?: never;
  head?: never; patch?: never; trace?: never;
};

export interface pendingPaths {
  "/v1/graph/threads": {
    parameters: { query?: never; header?: never; path?: never; cookie?: never };
    get: Get<{ query: { unit: string; cursor?: string; limit?: number }; path?: never }, ThreadsListEnvelope>;
  } & NoMethods;
  "/v1/graph/threads/{id}": {
    parameters: { query?: never; header?: never; path?: never; cookie?: never };
    get: Get<{ query?: never; path: { id: string } }, ThreadEnvelope>;
  } & NoMethods;
}
