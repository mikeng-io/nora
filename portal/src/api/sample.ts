// Invented people and places, answered in the exact shape of the contract, so every
// screen runs through the same client before the door it will call is open.
import type { components } from "./contract.gen";
import type {
  ThreadDetail,
  ThreadEnvelope,
  ThreadPerson,
  ThreadRow,
  ThreadsListEnvelope,
} from "./pending";

type Schemas = components["schemas"];

const UNIT = "unit-sample";
const you: ThreadPerson = { id: "person-you", name: "You" };
const theo: ThreadPerson = { id: "person-theo", name: "Theo" };
const mei: ThreadPerson = { id: "person-mei", name: "Mei" };
const ravi: ThreadPerson = { id: "person-ravi", name: "Ravi" };

const HOUR = 3_600_000;

const row = (r: Partial<ThreadRow> & { text: string }): ThreadRow => ({
  text: r.text,
  by: r.by ?? null,
  at: r.at ?? null,
  part: r.part ?? null,
  state: r.state ?? "current",
  reasoning: r.reasoning ?? null,
  items_since: r.items_since ?? null,
});

/** A time on a day from now, at an hour and minute of the local clock. */
function at(days: number, hour: number, minute = 0, now = new Date()): string {
  const d = new Date(now);
  d.setDate(d.getDate() + days);
  d.setHours(hour, minute, 0, 0);
  return d.toISOString();
}

function ago(hours: number, now = new Date()): string {
  return new Date(now.getTime() - hours * HOUR).toISOString();
}

function nextWeekday(day: number, now = new Date()): number {
  return ((day - now.getDay() + 7) % 7) || 7;
}

export function sampleThreads(now = new Date()): ThreadDetail[] {
  const evening = now.getHours() < 17 ? at(0, 18, 0, now) : new Date(now.getTime() + 2 * HOUR).toISOString();
  const monday = nextWeekday(1, now);
  const tuesday = nextWeekday(2, now);
  const wednesday = nextWeekday(3, now);
  return [
    {
      id: "thread-dinner",
      unit: UNIT,
      kind: "intention",
      state: "open",
      text: "Find a place for Wednesday's dinner",
      people: [you, theo, mei, ravi],
      changed_at: ago(1, now),
      asserted_at: ago(30, now),
      next_delivery_at: evening,
      items_since: 3,
      reasoning: null,
      rests_on: [
        row({ text: "“Somewhere we can hear each other this time.”", by: mei, at: ago(44, now) }),
        row({ text: "Harbour Lane seats eight and takes no deposit.", by: null, at: ago(29, now), part: "fact", reasoning: "told" }),
        row({ text: "An early table suits most of you.", by: null, at: ago(48, now), part: "guess", reasoning: "abduced", items_since: 3 }),
      ],
      next: [
        { text: "Ask Theo, if there is still no answer", people: [theo], next_delivery_at: evening },
        { text: "Tell the room which place it is", people: [you, theo, mei, ravi], next_delivery_at: at(0, 20, 0, now) },
        { text: "Send everyone the way there", people: [you, theo, mei, ravi], next_delivery_at: at(wednesday, 17, 0, now) },
      ],
      happened: [
        { kind: "deed", text: "Looked up quiet places that seat eight", outcome: "done", at: ago(29, now), incomplete: false },
      ],
    },
    {
      id: "thread-passport",
      unit: UNIT,
      kind: "intention",
      state: "open",
      text: "Remind you to renew your passport before Kyoto",
      people: [you],
      changed_at: ago(16, now),
      asserted_at: ago(16, now),
      next_delivery_at: at(monday, 9, 0, now),
      items_since: 0,
      reasoning: null,
      rests_on: [
        row({ text: "“remind me about the passport monday, not before”", by: you, at: ago(16, now) }),
        row({ text: "Your passport ends in March.", by: null, at: ago(24 * 40, now), part: "fact", reasoning: "told" }),
      ],
      next: [
        { text: "Remind you, with the form", people: [you], next_delivery_at: at(monday, 9, 0, now) },
        { text: "Ask whether it has arrived", people: [you], next_delivery_at: at(monday + 14, 9, 0, now) },
      ],
      happened: [],
    },
    {
      id: "thread-boiler",
      unit: UNIT,
      kind: "situation",
      state: "open",
      text: "The boiler is repaired on Tuesday",
      people: [theo, you],
      changed_at: ago(26, now),
      asserted_at: ago(26, now),
      next_delivery_at: at(tuesday, 18, 0, now),
      items_since: 1,
      reasoning: "told",
      rests_on: [
        row({ text: "“plumber confirmed tues morning, i’ll be in”", by: theo, at: ago(26, now) }),
      ],
      next: [{ text: "Ask Theo how it went", people: [theo], next_delivery_at: at(tuesday, 18, 0, now) }],
      happened: [],
    },
    {
      id: "thread-taipei",
      unit: UNIT,
      kind: "situation",
      state: "open",
      text: "Ravi is moving to Taipei in February",
      people: [ravi],
      changed_at: ago(24 * 10, now),
      asserted_at: ago(24 * 10, now),
      next_delivery_at: null,
      items_since: 12,
      reasoning: "told",
      rests_on: [row({ text: "“lease is signed. feb it is”", by: ravi, at: ago(24 * 10, now) })],
      next: [],
      happened: [],
    },
  ];
}

const source = { source: "sample", complete: true, failed: [] };
const bare = { scope: null, trace: null };

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function rooms(when: string): Schemas["rooms.list"] {
  return {
    ...bare,
    outcome: "ok",
    when,
    from: source,
    payload: {
      items: [
        { id: "room-hikers", platform: "signal", unit: UNIT, name: "Sunday hikers" },
        { id: "room-flat", platform: "whatsapp", unit: UNIT, name: "Flat 12" },
      ],
      order: "name",
      complete: true,
      next_cursor: null,
    },
  };
}

function threadList(when: string, now: Date): ThreadsListEnvelope {
  const items = sampleThreads(now).map(
    ({ rests_on: _r, next: _n, happened: _h, ...item }) => item,
  );
  return { ...bare, outcome: "ok", when, from: source, payload: { items, order: "owed_soonest", complete: true, next_cursor: null } };
}

function thread(id: string, when: string, now: Date): ThreadEnvelope {
  const found = sampleThreads(now).find((t) => t.id === id);
  return found
    ? { ...bare, outcome: "ok", when, from: source, payload: found }
    : { ...bare, outcome: "nothing_found", when, from: source, payload: null };
}

/** Answers the client's requests from the sample, as the door would. */
export async function sampleFetch(input: Request): Promise<Response> {
  const now = new Date();
  const when = now.toISOString();
  const path = new URL(input.url, location.origin).pathname;
  if (path === "/v1/management/rooms") return json(rooms(when));
  if (path === "/v1/graph/threads") return json(threadList(when, now));
  const match = /^\/v1\/graph\/threads\/([^/]+)$/.exec(path);
  if (match?.[1]) return json(thread(decodeURIComponent(match[1]), when, now));
  return json({ error: "not in the sample" }, 404);
}
