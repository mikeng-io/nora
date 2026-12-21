// Sample answers for routes already merged, typed by the generated contract.
import type { components } from "../contract.gen";
import { ago, ok, page, people, rooms, UNIT } from "./common";
import { sampleState } from "./state";
import { now as clockNow } from "../../now";

type S = components["schemas"];
const { you, theo, mei, ravi } = people;

export function identities(): S["identities.list"] {
  return ok(page([you, theo, mei, ravi].map((p) => ({ id: p.id, display_name: p.name })), "name"));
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
  ] satisfies S["ClaimItem"][]).filter((c) => !sampleState.forgotten.has(c.id)).map(shown)));
}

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
        { type: "Callout", props: { tone: "warning", title: "Bring water", text: "Nothing is sold on the way up." } },
      ] },
      { type: "Section", props: { title: "Who brings what" }, children: [
        { type: "Table", props: { columns: ["Who", "Brings"], rows: [["Theo", "First aid kit"], ["Mei", "Snacks"], ["Ines", "Map and water"]] } },
      ] },
      { type: "Section", props: { title: "Sources" }, children: [
        { type: "Sources", props: { items: [{ title: "Country park trail notes", url: "https://example.com/trail", asOf: "2026-12-12" }] } },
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
  const spec = id === "doc-hill" ? trip : { version: 1, root: { type: "Page", props: { title: item.title }, children: [
    { type: "Markdown", props: { text: "This sample document has only a title and a line of text." } },
  ] } };
  return ok({ ...item, spec, media: [], blobs: [] });
}

export function revisions(id: string, now = clockNow()): S["document_revisions.list"] {
  const item = docItems(now).find((d) => d.id === id);
  const n = item?.revision ?? 0;
  return ok(page(Array.from({ length: n }, (_, i) => ({
    revision: n - i, title: item!.title, recorded_at: ago(20 + i * 30, now), written_by: i === 1 ? ("person" as const) : ("nora" as const),
  })), "newest"));
}

export function positions(now = clockNow()): S["positions.list"] {
  const reading = (minutes: number, lat: number, lng: number, driving: boolean | null) => ({
    coordinate: { latitude: lat, longitude: lng, accuracy_m: 20 },
    taken_at: new Date(now.getTime() - minutes * 60_000).toISOString(),
    age_seconds: minutes * 60, stale: false, driving,
  });
  return ok(page([
    { person_id: theo.id, name: theo.name, sharing: "sharing", position: reading(2, 22.31, 114.17, true) },
    { person_id: mei.id, name: mei.name, sharing: "sharing", position: reading(4, 22.3, 114.18, null) },
    { person_id: ravi.id, name: ravi.name, sharing: "not_sharing", position: null },
  ]));
}
