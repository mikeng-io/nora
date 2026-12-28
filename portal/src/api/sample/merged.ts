// Sample answers for routes already merged, typed by the generated contract.
import type { components } from "../contract.gen";
import { demo } from "../demo";
import { ago, nothing, ok, page, people, roomRef, rooms, UNIT } from "./common";
import { coordinate, groundAt, newestOf } from "./days";
import { written } from "./documents";
import { blobs } from "./pictures";
import { announce, quiet, sampleState } from "./state";
import { now as clockNow } from "../../now";

type S = components["schemas"];
const { you, theo, mei, ravi } = people;

export function accounts(): S["accounts.list"] {
  // Whoever has only just set her up has none before they brought one.
  if (sampleState.anew) return ok(page<S["AccountItem"]>(sampleState.first ? [{ id: "account-first", platform: sampleState.first.platform, label: sampleState.first.digits ? `…${sampleState.first.digits}` : sampleState.first.name, can: ["link"], reason: null }] : []));
  return ok(page(([
    { id: "account-signal", platform: "signal", label: "…4821", can: ["link", "unlink"], reason: null },
    { id: "account-discord", platform: "discord", label: "ines.k", can: [], reason: "account_not_proved" },
  ] satisfies S["AccountItem"][]).filter((a) => !sampleState.unlinked.has(a.id))));
}

/** How they prove that it is them; the first is always there, so that the sample can ask for it. */
export function proofs(now = clockNow()): S["proofs.list"] {
  return ok(page(sampleState.proofs.map(({ daysAgo, ...proof }) => ({ ...proof, added_at: ago(24 * daysAgo, now), removable: true, reason: null })), "added_at,id"));
}

/** The open request between their Signal account and a second one. Theirs is the one she knew first. */
export function links(): S["links.list"] {
  const { link } = sampleState;
  if (!link) return ok(page<S["LinkItem"]>([], "opened_at,id"));
  const mine = { platform: "signal", label: "…4821", yours: true, approved: link.approved }, theirs = { platform: "whatsapp", label: "…0932", yours: false, approved: false };
  return ok(page<S["LinkItem"]>([{
    id: link.id, revision: "effect-1", state: "open", asked: link.from === "asked" ? mine : theirs, brought: link.from === "asked" ? theirs : mine,
    effect: { survivor: link.from, joins_access: true, joins_private_conversation: true, ends_other_sign_ins: true },
    opened_at: new Date(link.opened).toISOString(), until: new Date(link.opened + 3 * 3_600_000).toISOString(),
  }], "opened_at,id"));
}

export function sessions(now = clockNow()): S["sessions.list"] {
  const day = 86_400_000;
  return ok(page(([
    { id: "session-here", current: true, method: "code", opened_at: ago(3, now), expires_at: new Date(now.getTime() + 13 * day).toISOString() },
    { id: "session-laptop", current: false, method: "other", opened_at: ago(24 * 6, now), expires_at: new Date(now.getTime() + 8 * day).toISOString() },
  ] satisfies S["SessionItem"][]).filter((s) => !sampleState.endedSessions.has(s.id))));
}

export function clientSignIns(): S["client_sign_ins.list"] {
  return ok(page(([
    { id: "grant-cli", claimed_name: "nora on Ines's laptop", kinds: null, approved_at: ago(24 * 10), last_used_at: null, current: false },
    { id: "grant-notes", claimed_name: "Trail notes", kinds: ["files.publish", "files.revise", "intake.message"], approved_at: ago(24 * 31), last_used_at: null, current: false },
  ] satisfies S["ClientSignInItem"][]).filter((s) => !sampleState.endedSessions.has(s.id)), "approved_at,id"));
}

export function notifiedDevices(): S["notified_devices.list"] {
  const live = new Set(sessions().payload!.items.map((s) => s.id));
  return ok(page(sampleState.notified.filter((d) => live.has(d.session)).map((d) => ({ ...d, current: d.session === "session-here" })), "added_at,id"));
}

type DeviceChange = S["notified_device_operations.add_notified_device"] | S["notified_device_operations.renew_notified_device"] | S["notified_device_operations.remove_notified_device"];
/** One device a session: added again, it is the same. */
export function changeDevice(op: DeviceChange): S["management_operations.result"] {
  const had = sampleState.notified.find((d) => (op.kind === "add_notified_device" ? d.session === "session-here" : d.id === op.subject));
  const subject = had?.id ?? (op.kind === "add_notified_device" ? "bell-here" : null), others = sampleState.notified.filter((d) => d !== had);
  if (op.kind === "add_notified_device") sampleState.notified = [...others, { id: subject!, label: op.label, session: "session-here", added_at: clockNow().toISOString() }];
  else if (op.kind === "remove_notified_device") sampleState.notified = others;
  announce("you");
  const outcome = subject ? "complete" as const : "rejected" as const;
  return { ...ok({ id: op.id, kind: op.kind, subject, outcome, reason: subject ? null : "no_such_device" as const, recorded_at: clockNow().toISOString() }), outcome };
}

export function roomItem(id: string): S["rooms.item"] | null {
  const room = Object.values(rooms).find((r) => r.id === id);
  return room ? ok(room) : null;
}

/** What Nora believes about who is signed in, less what they called wrong or had forgotten. */
export function claims(now = clockNow()): S["claims.list"] {
  return ok(page(held(now).filter((c) => !sampleState.hidden.has(c.id)), "asserted_at desc,id"));
}

export function held(now = clockNow()): S["ClaimItem"][] {
  const base = { unit: UNIT, state: "current" as const, disputed_at: null, prediction: null, verdict: null, since: null, until: null, title: null, summary: null, attribute: null, value: null, under: null, confidence: "high" as const };
  const ines = { id: you.id, name: you.name }, day = 86_400_000, inDays = (days: number) => new Date(now.getTime() + days * day).toISOString();
  /** A fact as a card tells it, with the one message it was told in. */
  const told = (id: string, attribute: string, value: string, title: string, days: number, summary: string, note: string, words: string): S["ClaimItem"] => ({
    ...base, id: `claim-${id}`, part: "fact", reasoning: "told", attribute, value, title, summary, text: note, asserted_at: ago(24 * days, now), from_direct_room: false, room: roomRef(rooms.flat),
    sources: [{ text: words, sent_at: ago(24 * days, now), sent_by: ines, attached: [] }],
  });
  const all: S["ClaimItem"][] = [
    told("home", "home", "Flat 12, with Theo", "Shares Flat 12 with Theo", 70, "Ines shares Flat 12 with Theo.", "Ines lives in Flat 12 and shares it with Theo. Nothing says that either plans to move.", "theo and i are both home, flat 12, top bell"),
    told("work", "work", "Teaches geography", "Geography teacher", 64, "Ines teaches geography at a secondary school.", "Ines teaches geography at a secondary school, with field trips in spring. Which school it is, is not known.", "year nine geography tomorrow, wish me luck"),
    told("guide", "role", "Edits the trail guide", "Trail guide project", 21, "Ines edits the trail guide for the ferry company and answers for its texts.", "Ines edits the trail guide that the four make for the ferry company. She answers for its texts; Mei draws the maps. Who invoices is not known.", "send me the texts, i edit, mei does the maps"),
    told("birthday", "birthday", "2 August", "Birthday on 2 August", 140, "Ines has her birthday on 2 August; the year is not known.", "Ines has her birthday on 2 August. The room surprised her for the last one. The year is not known.", "you all remembered! best second of august in years"),
    told("languages", "languages", "English and Cantonese", "English and Cantonese", 90, "Ines uses English and Cantonese, and takes an answer in either.", "Ines uses English and Cantonese, often both at once, and takes an answer in whichever she used last.", "either is fine, i switch without noticing"),
    told("bike", "other", "A blue folding bike", "Bicycle", 33, "Ines has a blue folding bike that fits on the ferry.", "Ines has a blue folding bike which she takes on the ferry. It was repaired in November and is back.", "the blue one folds, so yes it fits"),
    told("quiet", "instruction", "No reminders before nine", "No reminders before nine", 28, "Nora sends Ines no reminder before nine in the morning.", "Ines wants no reminder before nine in the morning, in any room, until she says otherwise.", "nothing before nine please nora"),
    {
      ...base, id: "claim-vegetarian", part: "fact", reasoning: "told", attribute: "constraint", value: "No meat", title: "Vegetarian", text: "You are vegetarian.",
      asserted_at: ago(24 * 49, now), from_direct_room: true, room: null,
      sources: [{ text: "still vegetarian btw", sent_at: ago(24 * 49, now), sent_by: ines, attached: [] }],
    },
    {
      ...base, id: "claim-knee", part: "situation", reasoning: "told", title: "Sore left knee", until: inDays(12),
      summary: "Your left knee is sore, so no steep descents this month.",
      text: "Your left knee is sore, so no steep descents this month. It was sore in spring as well and passed after some weeks. Stairs are to be asked about first.",
      asserted_at: ago(24 * 5, now), from_direct_room: true, room: null,
      sources: [{ text: "knee is playing up again, no more stairs for me till january", sent_at: ago(24 * 5, now), sent_by: ines, attached: [] }],
    },
    {
      ...base, id: "claim-print", part: "situation", reasoning: "told", title: "Print night at Mei's studio", until: inDays(6),
      summary: "Mei opens her studio for an evening of printing; the paper is still missing.", text: "Mei opens her studio for an evening of printing. Two people come so far, and the paper is still missing.",
      asserted_at: ago(24 * 6, now), from_direct_room: false, room: roomRef(rooms.hikers),
      sources: [{ text: "monday! put me down", sent_at: ago(24 * 6, now), sent_by: ines, attached: [] }],
    },
    {
      ...base, id: "claim-print-paper", under: "claim-print", part: "situation", reasoning: "told", title: "Who brings the paper", summary: "You asked who brings the paper; Theo may pass the shop.",
      text: "You asked who brings the paper, for Mei has only ten sheets. Theo may pass the shop on Monday.",
      asserted_at: ago(24 * 5.5, now), from_direct_room: false, room: roomRef(rooms.hikers),
      sources: [{ text: "do we bring anything?", sent_at: ago(24 * 5.5, now), sent_by: ines, attached: [] }],
    },
    {
      ...base, id: "claim-kyoto", part: "situation", reasoning: "told", confidence: "medium", since: inDays(74), until: inDays(81),
      text: "You are going to Kyoto in March. The days off are booked for its first week; flights were not mentioned, so the dates may still move.",
      asserted_at: ago(24 * 16, now), from_direct_room: false, room: roomRef(rooms.flat),
      sources: [{ text: "booked the days off for kyoto, first week of march", sent_at: ago(24 * 16, now), sent_by: ines, attached: [] }],
    },
    {
      ...base, id: "claim-bills", part: "trait", reasoning: "induced", title: "Pays the flat's bills", summary: "You pay the flat's bills and split them after.", text: "You are the one who pays the flat's bills and splits them after: the electricity every month, and the internet.",
      asserted_at: ago(24 * 12, now), from_direct_room: false, room: roomRef(rooms.flat),
      sources: [
        { text: "paid the electric, ill send the split", sent_at: ago(24 * 12, now), sent_by: ines, attached: [] },
        { text: "internet is done too", sent_at: ago(24 * 41, now), sent_by: ines, attached: [] },
      ],
    },
    {
      ...base, id: "claim-plan-ahead", state: "disputed", disputed_at: ago(24 * 2, now), part: "trait", reasoning: "induced", confidence: "medium", title: "Likes a plan settled early", text: "You like a plan settled a day ahead.",
      asserted_at: ago(24 * 9, now), from_direct_room: false, room: roomRef(rooms.hikers),
      sources: [
        { text: "can we lock it in tonight so i can sleep", sent_at: ago(24 * 9, now), sent_by: ines, attached: [] },
        { text: "ok settled, thanks all", sent_at: ago(24 * 23, now), sent_by: ines, attached: [] },
      ],
    },
    ...([["hills", "Hill walks", "You go up a hill with the others most Sundays."], ["tea", "Milk tea, less sugar", "You order milk tea with less sugar whenever the room stops for one."], ["film", "Film photography", "You photograph on film and wait for the prints before you show them."]] as const).map(([id, title, text], i): S["ClaimItem"] => ({
      ...base, id: `claim-${id}`, part: "trait", reasoning: "induced", title, text,
      asserted_at: ago(24 * (20 + i * 6), now), from_direct_room: false, room: roomRef(rooms.hikers),
      sources: [{ text: "Seen on four occasions.", sent_at: ago(24 * (20 + i * 6), now), sent_by: null, attached: [] }],
    })),
    {
      ...base, id: "claim-mornings", part: "guess", reasoning: "abduced", confidence: "low", title: "Prefers mornings", until: inDays(9), text: "You prefer mornings.",
      asserted_at: ago(48, now), from_direct_room: false, room: roomRef(rooms.hikers),
      sources: [{ text: "You answered before eight on nine of the last ten days.", sent_at: ago(48, now), sent_by: null, attached: [] }],
    },
    {
      ...base, id: "claim-window", part: "guess", reasoning: "abduced", confidence: "low", title: "Ferry over train", until: inDays(20), text: "You would rather take the ferry than the train when there is time.",
      asserted_at: ago(24 * 3, now), from_direct_room: false, room: roomRef(rooms.hikers),
      sources: [{ text: "You took the longer way over the water three times this month.", sent_at: ago(24 * 3, now), sent_by: null, attached: [] }],
    },
  ];
  return all.sort((a, b) => Date.parse(b.asserted_at) - Date.parse(a.asserted_at));
}

const asWritten = (now: Date) => [
  { id: "doc-hill", title: "The Peak on Sunday", revision: 3, state: "active" as const, created_at: ago(24 * 4, now), changed_at: ago(20, now), platform: "signal", room: roomRef(rooms.hikers), created_by: { id: "nora", name: "Nora" } },
  { id: "doc-boiler", title: "Boiler repair: what the plumber said", revision: 1, state: "active" as const, created_at: ago(26, now), changed_at: ago(26, now), platform: "whatsapp", room: roomRef(rooms.flat), created_by: { id: "nora", name: "Nora" } },
  { id: "doc-kyoto", title: "Kyoto in March", revision: 5, state: "active" as const, created_at: ago(24 * 20, now), changed_at: ago(24 * 2, now), platform: "portal", room: null, created_by: { id: "nora", name: "Nora" } },
  { id: "doc-dinner", title: "年廿八大掃除同團年飯安排：分工、座位同預算", revision: 1, state: "active" as const, created_at: ago(24 * 30, now), changed_at: ago(24 * 6, now), platform: "whatsapp", room: roomRef(rooms.flat), created_by: { id: "nora", name: "Nora" } },
  { id: "doc-rota", title: "Who cleans what", revision: 2, state: "archived" as const, created_at: ago(24 * 400, now), changed_at: ago(24 * 380, now), platform: "whatsapp", room: roomRef(rooms.flat), created_by: { id: "nora", name: "Nora" } },
];
/** Those as they stand after what was done with them here. */
const docItems = (now: Date): S["DocumentItem"][] => asWritten(now)
  .map((d) => ({ ...d, state: sampleState.documents.get(d.id) ?? d.state, revision: d.revision + (sampleState.restored.get(d.id)?.length ?? 0) }))
  .filter((d) => d.state !== "deleted");
/** The version whose words another one has: its own, or the one that was made current again. */
const wordsOf = (id: string, n: number, now: Date): number => {
  const first = asWritten(now).find((d) => d.id === id)!.revision;
  return n > first ? wordsOf(id, sampleState.restored.get(id)![n - first - 1]!, now) : n;
};

export function documents(state = "active", now = clockNow(), room: string | null = null): S["documents.list"] {
  return ok(page(docItems(now).filter((d) => d.state === state && (!room || d.room?.id === room)), "updated"));
}

export function documentSearch(words: string, state = "active", room: string | null = null, now = clockNow()): S["documents.list"] {
  const q = words.toLowerCase();
  return ok(page(docItems(now).filter((d) => d.state === state && (!room || d.room?.id === room) && d.title.toLowerCase().includes(q)), "relevance"));
}

export function documentItem(id: string, now = clockNow()): S["documents.item"] | null {
  const item = docItems(now).find((d) => d.id === id);
  return item ? ok({ ...item, spec: written(id, wordsOf(id, item.revision, now), now), media: [], blobs: blobs() }) : null;
}

const versions = (id: string, now: Date) => {
  const item = docItems(now).find((d) => d.id === id);
  return Array.from({ length: item?.revision ?? 0 }, (_, i) => ({
    revision: item!.revision - i, title: item!.title, recorded_at: new Date(Date.parse(item!.changed_at) - i * 30 * 3_600_000).toISOString(), author: i === 1 ? ("person" as const) : ("nora" as const),
  }));
};

export function revisions(id: string, now = clockNow()): S["document_revisions.list"] {
  return ok(page(versions(id, now), "newest"));
}

export function revision(id: string, n: number, now = clockNow()): S["document_revisions.item"] | null {
  const one = versions(id, now).find((v) => v.revision === n);
  return one ? ok({ ...one, spec: written(id, wordsOf(id, n, now), now), media: [], blobs: blobs() }) : null;
}

type DocumentChange = S["document_operations.archive"] | S["document_operations.delete"] | S["document_operations.restore"];
/** Puts a document away, takes it away or brings it back, unless it is no longer as it was seen. */
export function changeDocument(op: DocumentChange, now = clockNow()): S["document_operations.result"] {
  const item = docItems(now).find((d) => d.id === op.subject), again = op.kind === "restore" ? op.revision : null;
  const reason = !item ? "no_such_document" : item.revision !== op.observed_revision ? "stale_revision" : again && item.state !== "active" ? "not_active" : null;
  if (!reason) {
    if (again) sampleState.restored.set(op.subject, [...(sampleState.restored.get(op.subject) ?? []), again]);
    else sampleState.documents.set(op.subject, op.kind === "archive" ? "archived" : op.kind === "delete" ? "deleted" : "active");
    announce("documents");
  }
  const outcome = reason ? "rejected" as const : "complete" as const;
  return { ...ok({ id: op.id, kind: op.kind, subject: op.subject, outcome, reason, revision: null, state: null, recorded_at: now.toISOString() }), outcome };
}

export function positions(now = clockNow()): S["positions.list"] {
  if (demo.locationDown.get()) return { ...nothing(), outcome: "unavailable" };
  const heard = (person: { id: string; name: string }): S["PositionItem"] => {
    const { at, place, driving, stay } = newestOf(person.id);
    const position = { coordinate: coordinate(place), taken_at: new Date(at).toISOString(), age_seconds: Math.round((now.getTime() - at) / 1000), stale: person === theo && quiet() !== null, driving };
    return { person, sharing: "sharing", position, place: driving ? null : groundAt(place) ?? stay?.place ?? null, since: stay?.since ?? null, since_at_least: false };
  };
  return ok(page([heard(you), heard(theo), heard(mei), { person: ravi, sharing: "not_sharing", position: null, place: null, since: null, since_at_least: false }]));
}
