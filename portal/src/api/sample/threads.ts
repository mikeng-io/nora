import type { Schemas, ThreadDetail, ThreadRow } from "../client";
import { ago, at, HOUR, nextWeekday, people, roomRef, rooms, UNIT } from "./common";
import { offerOn } from "./offers";
import { sampleAttached } from "./photos";
import { sampleState } from "./state";
import { PLACES } from "../../circle/sampleCity";
import { now as clockNow } from "../../now";
import { calendar } from "../../time";

const { you, theo, mei, ravi } = people;

type Row = Omit<ThreadRow, "id">;
type Part = Schemas["ThreadPart"];
const row = (r: Partial<Row> & { text: string | null }): Row => ({
  text: r.text,
  title: r.title ?? null,
  summary: r.summary ?? null,
  by: r.by ?? null,
  at: r.at ?? null,
  part: r.part ?? null,
  state: r.state ?? "current",
  reasoning: r.reasoning ?? null,
  items_since: r.items_since ?? null,
  form: r.form ?? r.part ?? "message",
  by_nora: r.by_nora ?? false,
  attached: r.attached ?? (r.form === "media" ? [{ kind: "image", description: r.text, picture: null }] : []),
  room: null,
});

/** A thread as Nora answers it, by an address that is not the id of the row it stands on. */
function whole(thread: Open, now: Date): ThreadDetail {
  const named = <T extends { text: string | null; at?: string | null }>(rows: T[]) => rows.map((r) => ({ ...r, id: `${thread.id}/${r.text ?? r.at}` }));
  const room = Object.values(rooms).find((r) => r.id === threadRoom[thread.id]) ?? null;
  const said = thread.rests_on.map((r) => ({ ...r, room: r.part || !room ? null : roomRef(room) }));
  const next = thread.next.map((n) => ({ thread: null, ...n }));
  return { ending: null, ended_at: null, changed_by: null, stoppable: false, stopped: false, event: null, owed: null, offer: offerOn(thread.id, now), title: null, summary: null, since: null, until: null, sort: null, parts: [], whose: thread.kind === "situation" || thread.event ? "people" : "nora", ...thread, anchor: thread.id.replace("thread-", "row-"), rests_on: named(said), picture: said.filter((r) => r.attached.some((a) => a.picture)).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""))[0]?.attached.find((a) => a.picture)?.picture ?? null, next: named(next), room: room && roomRef(room) };
}

export function sampleThreads(now = clockNow()): ThreadDetail[] {
  const soonest = (th: ThreadDetail) => [th.next_delivery_at, ...th.next.map((n) => n.next_delivery_at)].filter((d) => d !== null).sort()[0] ?? "9";
  return threads(now).map((th) => whole(th, now)).sort((a, b) => soonest(a).localeCompare(soonest(b)));
}

/** What takes place: its places by their keys on the sample's map, and only what of the time was said. */
const event = (created_by: Schemas["PersonRef"] | null, keys: string[], time: Partial<Schemas["ThreadEvent"]>): Schemas["ThreadEvent"] => ({
  since: null, until: null, date: null, part_of_day: null, due: false, overdue: false, created_by, places: keys.map((key) => ({ id: `place-${key}`, name: PLACES[key]!.name, point: null, words: null })), ...time,
});
/** The open threads whose event lies in a span, in the order they begin. */
export function sampleComing(since: string | null, until: string | null): ThreadDetail[] {
  const day = 86_400_000;
  return sampleThreads().filter((th) => th.state === "open").flatMap((th) => {
    const e = th.event, from = e?.since ? Date.parse(e.since) : e?.date ? calendar.instant(e.date) : null;
    if (from === null) return [];
    const to = e!.until ? Date.parse(e!.until) : e!.since ? from : from + day;
    return (!since || to > Date.parse(since) || from >= Date.parse(since)) && (!until || from < Date.parse(until)) ? [{ th, from }] : [];
  }).sort((a, b) => a.from - b.from).map(({ th }) => th);
}

type Unsaid = "whose" | "sort" | "parts" | "title" | "summary" | "since" | "until" | "ending" | "ended_at" | "changed_by" | "stoppable" | "stopped" | "event" | "owed" | "offer" | "picture";
type Open = Omit<ThreadDetail, Unsaid | "anchor" | "room" | "rests_on" | "next"> & Partial<Pick<ThreadDetail, Unsaid>> & {
  rests_on: Row[];
  next: (Omit<Schemas["ThreadNext"], "id" | "thread"> & { thread?: string })[];
};
/** Something that hangs under a matter and is told inside it. */
const part = (id: string, sort: NonNullable<Part["sort"]>, hours: number, now: Date, more: Pick<Part, "title" | "summary" | "people"> & Partial<Part>): Part =>
  ({ id, thread: `thread-${id}`, sort, text: more.summary, at: ago(hours, now), earlier: false, ...more });

function threads(now: Date): Open[] {
  const evening = now.getHours() < 17 ? at(0, 18, 0, now) : new Date(now.getTime() + 2 * HOUR).toISOString();
  const monday = nextWeekday(1, now);
  const tuesday = nextWeekday(2, now);
  const wednesday = nextWeekday(3, now);
  const friday = nextWeekday(5, now);
  const passportStopped = sampleState.stopped.has("thread-passport");
  return [
    {
      id: "thread-dinner",
      unit: UNIT,
      kind: "intention",
      state: "open",
      text: "Find a place for Wednesday's dinner",
      people: [you, theo, mei, ravi],
      event: event(you, ["pier", "kiln"], { since: at(wednesday, 19, 30, now) }),
      changed_at: ago(1, now),
      asserted_at: ago(30, now),
      next_delivery_at: null,
      items_since: 3,
      reasoning: null,
      rests_on: [
        row({ text: "Somewhere we can hear each other this time.", by: mei, at: ago(44, now) }),
        row({ title: "Harbour Lane has a table for eight", summary: "It is held until noon tomorrow, without a deposit.", text: "Harbour Lane seats eight and takes no deposit. The page of the restaurant says a table is held until noon of the day after it is asked for; whether that holds in December is not known.", by: null, at: ago(29, now), part: "fact", reasoning: "told" }),
        row({ text: "An early table suits most of you.", by: null, at: ago(48, now), part: "guess", reasoning: "abduced", items_since: 3 }),
      ],
      next: [
        ...(sampleState.picks.has(`offer-dinner/${theo.id}`) ? [] : [{ text: "Ask Theo, if there is still no answer", people: [theo], next_delivery_at: evening }]),
        { text: "Tell the room which place it is", people: [you, theo, mei, ravi], next_delivery_at: at(0, 20, 0, now) },
        { text: "Send everyone the way there", people: [you, theo, mei, ravi], next_delivery_at: at(wednesday, 17, 0, now) },
      ],
      happened: [
        { kind: "deed", text: "Looked up quiet places that seat eight", outcome: "answered", at: ago(29, now), incomplete: false },
      ],
    },
    {
      id: "thread-football",
      unit: UNIT,
      kind: "situation",
      sort: "plan",
      state: "open",
      title: "Football at the park pitches tonight",
      summary: "The pitch is booked for eight and one player is still missing.",
      text: "Theo booked the pitch for eight and needs one more. Ravi is in and Mei cannot come. Whether Ines plays is open. The bag of bibs is probably at Theo's.",
      event: event(theo, ["pitch"], { since: at(0, 20, 0, now), until: at(0, 22, 0, now) }),
      people: [theo, ravi, you],
      changed_at: ago(3, now),
      asserted_at: ago(50, now),
      next_delivery_at: null,
      items_since: 0,
      reasoning: "told",
      rests_on: [
        row({ text: "booked the pitch sunday 8pm, need one more", by: theo, at: ago(50, now), attached: [sampleAttached("photo-6-0")] }),
        row({ text: "in", by: ravi, at: ago(49, now) }),
        row({ text: "can’t, sorry!", by: mei, at: ago(27, now), attached: [sampleAttached("photo-5-0", false)] }),
      ],
      next: [{ text: "Tell Theo who is in", people: [theo], next_delivery_at: at(0, 19, 0, now) }],
      happened: [],
    },
    {
      id: "thread-print",
      unit: UNIT,
      kind: "situation",
      state: "open",
      title: "Print night at Mei's studio on Monday",
      summary: "Mei opens her studio on Monday evening; two people come so far.",
      text: "Mei opens her studio on Monday evening because she has ink left over. Two people come so far. The street bell is broken, so somebody has to be let in.",
      event: event(mei, ["studio"], { since: at(monday, 19, 0, now), until: at(monday, 22, 0, now) }),
      people: [mei, you, theo],
      changed_at: ago(20, now),
      asserted_at: ago(70, now),
      next_delivery_at: null,
      items_since: 2,
      reasoning: "told",
      sort: "plan",
      parts: [
        part("print-paper", "question", 4, now, { title: "Who brings the paper", summary: "Mei has ink but only a few sheets left. Theo may pass the shop on Monday.", people: [theo] }),
        part("print-names", "plan", 20, now, { title: "Who comes to print night", summary: "You and Theo said yes. Ravi has yet to answer.", people: [you, theo] }),
        part("print-day", "question", 66, now, { title: "Monday or Tuesday", summary: "Mei could do either evening.", people: [mei], earlier: true }),
        part("print-first", "plan", 60, now, { title: "First names for print night", summary: "Only Theo had said yes.", people: [theo], earlier: true }),
      ],
      rests_on: [
        row({ text: "come make something monday, i have too much ink", by: mei, at: ago(70, now), attached: ["photo-0-0", "photo-7-2", "photo-13-1"].map((id) => sampleAttached(id)) }),
        row({ text: "monday or tuesday, both work for me", by: mei, at: ago(69.9, now) }),
        row({ text: "monday! put me down", by: theo, at: ago(60, now) }),
        row({ text: "in too. do we bring anything? i still have the lino from last year, two rollers, and a box of those small brushes nobody ever wanted, so if somebody can carry it up the stairs i am happy to leave all of it at the studio for good. also is there a table we can cut on, or should we do the cutting at home first and only print there", by: you, at: ago(22, now) }),
        row({ text: "A table with three cut lino blocks and an open tin of blue ink", form: "media", by: mei, at: ago(20.2, now), attached: [{ ...sampleAttached("photo-3-0"), description: "A table with three cut lino blocks and an open tin of blue ink" }] }),
        row({ text: "paper is the problem, i have ten sheets", by: mei, at: ago(20.1, now) }),
        row({ text: null, attached: [{ kind: "voice", description: null, picture: null }], by: ravi, at: ago(12, now) }),
        row({ text: "https://en.wikipedia.org/wiki/Relief_printing", by: mei, at: ago(8, now) }),
        row({ text: "this one sells it by weight https://www.example.com/paper/washi", by: theo, at: ago(4.2, now) }),
        row({ text: "might pass there monday, will tell you", by: theo, at: ago(4.1, now) }),
        row({ title: "Two people have said yes so far", summary: "Two people have said yes so far.", text: "Two people have said yes so far.", at: ago(4, now), part: "fact", reasoning: "deduced" }),
      ],
      next: [{ text: "Remind everyone about the broken bell", people: [you, theo], next_delivery_at: at(monday, 17, 30, now) }],
      happened: [],
    },
    ...sampleState.events.map((e): Open => ({
      id: e.thread,
      unit: UNIT,
      kind: "situation",
      state: "open",
      text: e.title,
      event: { ...event(you, [], { since: e.from, until: e.to }), places: [{ id: null, name: e.where, point: null, words: null }] },
      people: [you, ...Object.values(people).filter((p) => e.invited.includes(p.id))],
      changed_at: now.toISOString(),
      asserted_at: now.toISOString(),
      next_delivery_at: null,
      items_since: 0,
      reasoning: "told",
      rests_on: [row({ text: "You added this on the map.", by: you, at: now.toISOString() })],
      next: [{ text: "Remind everyone who is coming", people: [you], next_delivery_at: new Date(Date.parse(e.from) - 2 * HOUR).toISOString() }],
      happened: [],
    })),
    {
      id: "thread-passport",
      unit: UNIT,
      kind: "intention",
      state: passportStopped ? "settled" : "open",
      text: "Remind you to renew your passport before Kyoto",
      people: [you],
      changed_at: ago(16, now),
      asserted_at: ago(16, now),
      next_delivery_at: passportStopped ? null : at(monday, 9, 0, now),
      items_since: 0,
      reasoning: null,
      rests_on: [
        row({ text: "remind me about the passport monday, not before", by: you, at: ago(16, now) }),
        row({ text: "Your passport ends in March.", by: null, at: ago(24 * 40, now), part: "fact", reasoning: "told" }),
      ],
      next: passportStopped ? [] : [
        { text: "Ask whether it has arrived", people: [you], next_delivery_at: at(monday + 14, 9, 0, now) },
      ],
      happened: [],
      stoppable: !passportStopped,
      stopped: passportStopped,
      ...(passportStopped && { ending: "dropped", ended_at: now.toISOString() }),
    },
    {
      id: "thread-boiler",
      unit: UNIT,
      kind: "situation",
      sort: "plan",
      state: "open",
      title: "The boiler is repaired on Tuesday",
      summary: "The plumber comes on Tuesday morning and Theo stays in for it.",
      text: "The plumber comes on Tuesday morning and Theo stays in for it. No hour is known. If the part is wrong, it takes another week.",
      event: event(theo, ["flat"], { date: calendar.dateAt(Date.parse(at(tuesday, 9, 0, now))), part_of_day: "morning" }),
      people: [theo, you],
      changed_at: ago(26, now),
      asserted_at: ago(26, now),
      next_delivery_at: null,
      items_since: 1,
      reasoning: "told",
      rests_on: [
        row({ text: "plumber confirmed tues morning, i’ll be in", by: theo, at: ago(26, now) }),
      ],
      next: [{ text: "Ask Theo how it went", people: [theo], next_delivery_at: at(tuesday, 18, 0, now) }],
      happened: [],
    },
    {
      id: "thread-guide",
      unit: UNIT,
      kind: "situation",
      sort: "ongoing",
      state: "open",
      title: "Trail guide 2.0 waits for the client",
      summary: "The texts and maps are done; the ferry company has yet to approve the cover.",
      event: event(null, [], { date: calendar.dateAt(Date.parse(at(friday, 9, 0, now))), due: true }),
      owed: { by: you, by_nora: false, to: null, to_nora: false },
      text: "The second edition of the trail guide is done but for the cover, which the ferry company has yet to approve. The printer keeps a place for it until Friday. Whether a late yes still makes that date is not known.",
      people: [you, mei],
      changed_at: ago(27, now),
      asserted_at: ago(24 * 6, now),
      next_delivery_at: null,
      items_since: 1,
      reasoning: "told",
      rests_on: [
        row({ text: "client has everything now, they only want to see the cover again", by: mei, at: ago(27, now) }),
        row({ text: "printer holds our slot till friday", by: you, at: ago(24 * 6, now) }),
      ],
      next: [{ text: "Ask Mei what the client said", people: [mei], next_delivery_at: at(wednesday, 10, 0, now) }],
      happened: [],
    },
    {
      id: "thread-tickets",
      unit: UNIT,
      kind: "situation",
      sort: "ongoing",
      state: "open",
      title: "The ferry tickets are not paid back yet",
      summary: "You paid for both ferry tickets; Theo pays his half back.",
      text: "You paid for both ferry tickets. Theo said he would pay his half back within the week, and nothing shows that he has.",
      event: event(null, [], { date: calendar.dateAt(now.getTime() - 3 * 86_400_000), due: true, overdue: true }),
      owed: { by: theo, by_nora: false, to: you, to_nora: false },
      people: [theo, you],
      changed_at: ago(24 * 9, now),
      asserted_at: ago(24 * 9, now),
      next_delivery_at: null,
      items_since: 3,
      reasoning: "told",
      rests_on: [row({ text: "will send you my half for the ferry this week!", by: theo, at: ago(24 * 9, now) })],
      next: [],
      happened: [],
    },
    {
      id: "thread-taipei",
      unit: UNIT,
      kind: "situation",
      sort: "ongoing",
      state: "open",
      text: "Ravi is moving to Taipei in February; he wrote on Tuesday that the lease is signed, and asked twice who wants his bookshelf. The day is not known, do not conclude one from the lease.",
      people: [ravi],
      changed_at: ago(24 * 10, now),
      asserted_at: ago(24 * 10, now),
      next_delivery_at: null,
      items_since: 12,
      reasoning: "told",
      rests_on: [row({ text: "lease is signed. feb it is", by: ravi, at: ago(24 * 10, now) })],
      next: [],
      happened: [],
    },
  ];
}

/** Where each sample thread's matter is talked about. */
export const threadRoom: Record<string, string | null> = {
  "thread-dinner": "room-hikers",
  "thread-football": "room-hikers",
  "thread-print": "room-hikers",
  "thread-passport": null,
  "thread-boiler": "room-flat",
  "thread-guide": "room-hikers",
  "thread-tickets": "room-flat",
  "thread-taipei": "room-hikers",
};
