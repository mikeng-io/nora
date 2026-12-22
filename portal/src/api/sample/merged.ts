// Sample answers for routes already merged, typed by the generated contract.
import type { components } from "../contract.gen";
import { demo } from "../demo";
import { ago, nothing, ok, page, people, rooms, UNIT } from "./common";
import { placeAt, tracksOf } from "../../circle/movement";
import { samplePlace, sampleWeek } from "./days";
import { quiet, sampleState } from "./state";
import { now as clockNow } from "../../now";

type S = components["schemas"];
const { you, theo, mei, ravi } = people;

export function identities(): S["identities.list"] {
  return ok(page([{ id: you.id, display_name: you.name, recognition: { state: "on", since: ago(24 * 30) } }], "id"));
}

export function accounts(): S["accounts.list"] {
  return ok(page([
    { id: "account-signal", platform: "signal", label: "Number ending 4821" },
    { id: "account-discord", platform: "discord", label: "ines.k" },
  ]));
}

export function sessions(now = clockNow()): S["sessions.list"] {
  const day = 86_400_000;
  return ok(page(([
    { id: "session-here", current: true, method: "code", opened_at: ago(3, now), expires_at: new Date(now.getTime() + 13 * day).toISOString() },
    { id: "session-laptop", current: false, method: "other", opened_at: ago(24 * 6, now), expires_at: new Date(now.getTime() + 8 * day).toISOString() },
  ] satisfies S["SessionItem"][]).filter((s) => !sampleState.endedSessions.has(s.id))));
}

export function roomList(): S["rooms.list"] {
  return ok(page([rooms.hikers, rooms.flat], "name"));
}

export function roomItem(id: string): S["rooms.item"] | null {
  const room = Object.values(rooms).find((r) => r.id === id);
  return room ? ok(room) : null;
}

export function claims(now = clockNow()): S["claims.list"] {
  const base = { unit: UNIT, state: "current" as const, disputed_at: null, prediction: null, verdict: null, window_end: null };
  const shown = (c: S["ClaimItem"]): S["ClaimItem"] =>
    sampleState.disputed.has(c.id) ? { ...c, state: "disputed", disputed_at: now.toISOString() } : c;
  return ok(page(([
    {
      ...base, id: "claim-vegetarian", part: "fact", reasoning: "told", text: "You are vegetarian.",
      asserted_at: ago(24 * 49, now), from_direct_room: true, room: null,
      sources: [{ text: "still vegetarian btw", said_at: ago(24 * 49, now), said_by: { id: you.id, name: you.name } }],
    },
    {
      ...base, id: "claim-knee", part: "situation", reasoning: "told", text: "Your left knee is sore, so no steep descents this month.",
      asserted_at: ago(24 * 5, now), from_direct_room: true, room: null,
      sources: [{ text: "knee is playing up again, no more stairs for me till january", said_at: ago(24 * 5, now), said_by: { id: you.id, name: you.name } }],
    },
    {
      ...base, id: "claim-kyoto", part: "fact", reasoning: "told", text: "You are going to Kyoto in March.",
      asserted_at: ago(24 * 16, now), from_direct_room: false, room: rooms.flat.name,
      sources: [{ text: "booked the days off for kyoto, first week of march", said_at: ago(24 * 16, now), said_by: { id: you.id, name: you.name } }],
    },
    {
      ...base, id: "claim-bills", part: "trait", reasoning: "induced", text: "You are the one who pays the flat's bills and splits them after.",
      asserted_at: ago(24 * 12, now), from_direct_room: false, room: rooms.flat.name,
      sources: [
        { text: "paid the electric, ill send the split", said_at: ago(24 * 12, now), said_by: { id: you.id, name: you.name } },
        { text: "internet is done too", said_at: ago(24 * 41, now), said_by: { id: you.id, name: you.name } },
      ],
    },
    {
      ...base, id: "claim-plan-ahead", part: "trait", reasoning: "induced", text: "You like a plan settled a day ahead.",
      asserted_at: ago(24 * 9, now), from_direct_room: false, room: rooms.hikers.name,
      sources: [
        { text: "can we lock it in tonight so i can sleep", said_at: ago(24 * 9, now), said_by: { id: you.id, name: you.name } },
        { text: "ok settled, thanks all", said_at: ago(24 * 23, now), said_by: { id: you.id, name: you.name } },
      ],
    },
    {
      ...base, id: "claim-mornings", part: "guess", reasoning: "abduced", text: "You prefer mornings.",
      asserted_at: ago(48, now), from_direct_room: false, room: rooms.hikers.name,
      sources: [{ text: "You answered before eight on nine of the last ten days.", said_at: ago(48, now), said_by: null }],
    },
    {
      ...base, id: "claim-window", part: "guess", reasoning: "abduced", text: "You would rather take the ferry than the train when there is time.",
      asserted_at: ago(24 * 3, now), from_direct_room: false, room: rooms.hikers.name,
      sources: [{ text: "You took the longer way over the water three times this month.", said_at: ago(24 * 3, now), said_by: null }],
    },
  ] satisfies S["ClaimItem"][]).filter((c) => !sampleState.forgotten.has(c.id)).map(shown)));
}

const spot = (id: string, name: string) => {
  const [lng, lat] = samplePlace(id).at;
  return { name, lat, lng };
};

const trip = {
  version: 1,
  root: {
    type: "Page",
    props: { title: "The Peak on Sunday", subtitle: "The walk, the way back and what to bring" },
    children: [
      { type: "Section", props: { title: "The short version" }, children: [
        { type: "Markdown", props: { text: "Meet at **Flat 12 at 08:40**. The loop takes about **two and a half hours**, and the café at the top opens at ten." } },
        { type: "Grid", props: { columns: 3 }, children: [
          { type: "Stat", props: { label: "Walking", value: "2 h 30", detail: "with a stop at the top" } },
          { type: "Stat", props: { label: "Climb", value: "310 m", detail: "steep for the first half hour" } },
          { type: "Stat", props: { label: "Forecast", value: "19 °C", detail: "dry until mid-afternoon" } },
        ] },
      ] },
      { type: "Section", props: { title: "Plan" }, children: [
        { type: "Timeline", props: { items: [
          { label: "08:40", title: "Meet at Flat 12" },
          { label: "09:10", title: "Start at the north gate", text: "Toilets are here, not at the top." },
          { label: "10:30", title: "Café at the top" },
          { label: "12:00", title: "Down by the east path" },
        ] } },
        { type: "Map", props: { caption: "Where the path comes out", places: [spot("peak", "The Peak")] } },
        { type: "Chart", props: { kind: "line", unit: "m", caption: "Height on the way: most of the climb is in the first half hour", data: [["08:40", 60], ["09:10", 90], ["09:40", 290], ["10:30", 400], ["11:10", 370], ["12:00", 350], ["12:40", 60]].map(([label, value]) => ({ label, value })) } },
        { type: "Callout", props: { tone: "warning", title: "Bring water", text: "Nothing is sold on the way up." } },
      ] },
      { type: "Section", props: { title: "Who brings what" }, children: [
        { type: "Checklist", props: { title: "Before you leave", items: [{ text: "First aid kit", owner: "Theo" }, { text: "Snacks", note: "Something salty this time", owner: "Mei" }, { text: "Map and water", owner: "Ines" }, { text: "A layer for the top" }] } },
      ] },
      { type: "Section", props: { title: "Sources" }, children: [
        { type: "Sources", props: { items: [{ title: "Country park trail notes", url: "https://example.com/trail", asOf: "2026-12-12" }] } },
      ] },
    ],
  },
};

const SPECS: Record<string, { props: object; children: object[] }> = {
  "doc-hill": trip.root,
  "doc-boiler": {
    props: { title: "Boiler repair: what the plumber said", subtitle: "Tuesday morning, Theo is in" },
    children: [
      { type: "Section", props: { title: "What is wrong" }, children: [
        { type: "Markdown", props: { text: "The **pressure valve** leaks, so the boiler shuts itself off. The burner is fine and does not need replacing." } },
        { type: "Grid", props: { columns: 2 }, children: [
          { type: "Stat", props: { label: "Quoted", value: "$1,450", detail: "part and labour" } },
          { type: "Stat", props: { label: "Time", value: "1 h 30", detail: "hot water off meanwhile" } },
        ] },
        { type: "Callout", props: { tone: "info", title: "Before Tuesday", text: "Clear the cupboard under the boiler." } },
      ] },
      { type: "Section", props: { title: "Who does what" }, children: [
        { type: "Table", props: { columns: ["Who", "What"], rows: [["Theo", "Lets the plumber in"], ["Ines", "Pays half"]] } },
        { type: "Contact", props: { items: [{ name: "The plumber", role: "Coming on Tuesday", note: "Rings the bell twice" }] } },
      ] },
      { type: "Section", props: { title: "If it goes off again" }, children: [
        { type: "Mermaid", props: { caption: "What to try before calling", source: "flowchart TD\n  A[It goes off] -->|wait ten minutes| B[Press reset]\n  B -->|it stays on| C[Carry on]\n  B -->|it goes off again| D[Call the plumber]" } },
      ] },
    ],
  },
  "doc-kyoto": {
    props: { title: "Kyoto in March", subtitle: "Five days, mostly on foot" },
    children: [
      { type: "Section", props: { title: "Where it stands" }, children: [
        { type: "Grid", props: { columns: 2 }, children: [
          { type: "Countdown", props: { label: "Until you land", date: "2027-03-14", detail: "a Sunday" } },
          { type: "Progress", props: { label: "Put aside", value: 6200, max: 9500, detail: "for flights and the four nights" } },
        ] },
        { type: "Chart", props: { kind: "donut", unit: "HK$", caption: "Where it goes, for one person", data: [{ label: "Flights", value: 4200 }, { label: "The room", value: 3100 }, { label: "Food", value: 1500 }, { label: "Trams and tickets", value: 700 }] } },
      ] },
      { type: "Section", props: { title: "The days" }, children: [
        { type: "Timeline", props: { items: [
          { label: "Day 1", title: "Arrive, walk the river", text: "Nothing booked. Early night." },
          { label: "Day 2", title: "Higashiyama before eight", text: "The lanes fill up by ten." },
          { label: "Day 3", title: "Arashiyama and back by tram" },
          { label: "Day 4", title: "Paper workshop", text: "Booked for two." },
          { label: "Day 5", title: "Market, then the airport train" },
        ] } },
      ] },
      { type: "Section", props: { title: "Still open" }, children: [
        { type: "Callout", props: { tone: "warning", title: "Your passport ends in March", text: "Renew it before the flights are booked." } },
        { type: "Accordion", props: { items: [{ title: "Rooms you looked at", text: "The one by the river is **quiet** and ten minutes from the tram.\n\nThe one by the station is cheaper, and louder." }, { title: "If it rains", text: "Swap day three with the paper workshop. They said yes to either day." }] } },
      ] },
    ],
  },
};

const docItems = (now: Date) => [
  { id: "doc-hill", title: "The Peak on Sunday", revision: 3, state: "active" as const, created_at: ago(24 * 4, now), updated_at: ago(20, now), platform: "signal", room: rooms.hikers.name, created_by: { id: "nora", name: "Nora" } },
  { id: "doc-boiler", title: "Boiler repair: what the plumber said", revision: 1, state: "active" as const, created_at: ago(26, now), updated_at: ago(26, now), platform: "whatsapp", room: rooms.flat.name, created_by: { id: "nora", name: "Nora" } },
  { id: "doc-kyoto", title: "Kyoto in March", revision: 5, state: "active" as const, created_at: ago(24 * 20, now), updated_at: ago(24 * 2, now), platform: "portal", room: null, created_by: { id: "nora", name: "Nora" } },
];

export function documents(now = clockNow()): S["documents.list"] {
  return ok(page(docItems(now), "updated"));
}

export function documentSearch(query: string, now = clockNow()): S["documents.list"] {
  const q = query.toLowerCase();
  return ok(page(docItems(now).filter((d) => d.title.toLowerCase().includes(q)), "relevance"));
}

export function documentItem(id: string, now = clockNow()): S["documents.item"] | null {
  const item = docItems(now).find((d) => d.id === id);
  if (!item) return null;
  const spec = { version: 1, root: { type: "Page", ...SPECS[id]! } };
  return ok({ ...item, spec, media: [], blobs: [] });
}

export function revisions(id: string, now = clockNow()): S["document_revisions.list"] {
  const item = docItems(now).find((d) => d.id === id);
  const n = item?.revision ?? 0;
  return ok(page(Array.from({ length: n }, (_, i) => ({
    revision: n - i, title: item!.title, recorded_at: new Date(Date.parse(item!.updated_at) - i * 30 * 3_600_000).toISOString(), written_by: i === 1 ? ("person" as const) : ("nora" as const),
  })), "newest"));
}

/** A phone is heard every half minute; the lost one stopped when it was lost. */
export function positions(now = clockNow()): S["positions.list"] {
  if (demo.locationDown.get()) return { ...nothing(), outcome: "unavailable" };
  const heard = Math.floor(now.getTime() / 30_000) * 30_000;
  const week = sampleWeek();
  const today = tracksOf(week.days[3], (id) => week.places.find((p) => p.id === id)?.at ?? null);
  const reading = (person: string, driving: boolean | null, lost: number | null = null) => {
    const taken = lost ?? heard;
    const [longitude, latitude] = placeAt(today.find((tr) => tr.person.id === person)!, taken)!;
    return { coordinate: { latitude, longitude, accuracy_m: 20 }, taken_at: new Date(taken).toISOString(), age_seconds: Math.round((now.getTime() - taken) / 1000), stale: lost !== null, driving };
  };
  return ok(page([
    { person_id: you.id, name: you.name, sharing: "sharing", position: reading(you.id, null) },
    { person_id: theo.id, name: theo.name, sharing: "sharing", position: reading(theo.id, true, quiet()) },
    { person_id: mei.id, name: mei.name, sharing: "sharing", position: reading(mei.id, null) },
    { person_id: ravi.id, name: ravi.name, sharing: "not_sharing", position: null },
  ]));
}
