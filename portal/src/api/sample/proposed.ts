// Sample answers for what the API does not serve yet (see ../proposed.ts).
import type {
  Act, Answer, LngLat, Me, Person, AskedAbout, Choices, ClientGrant, Doctrine, FileItem, Grant, Health, Lesson, MapWeek, NoraState,
  Offer, Passkey, PortalLine, Progress, Read, Skill, ThreadExtra, Tool,
} from "../proposed";
import { demo } from "../demo";
import { ago, at, people, rooms } from "./common";
import { peakMoment, samplePlace, sampleWeek } from "./days";
import { announce, sampleState } from "./state";
import { sampleThreads, threadRoom } from "./threads";
import { now as clockNow } from "../../now";

const { you, theo, mei, ravi } = people;

function read<T>(payload: T | null): Read<T> {
  return { outcome: payload === null ? "nothing_found" : "ok", when: clockNow().toISOString(), payload };
}

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
const complete: Act = { outcome: "complete" };

/* the portal room */

const compare = {
  kind: "compare" as const,
  columns: ["Harbour Lane", "Kiln Street"],
  rows: [
    { label: "Noise", values: ["Quiet", "Lively"] },
    { label: "Seats", values: ["Eight, inside", "Eight, outside"] },
    { label: "From you", values: ["25 min", "12 min"] },
  ],
  places: [samplePlace("pier"), samplePlace("kiln")],
  offer: "offer-dinner",
  thread: "thread-dinner",
};

let lines: PortalLine[] = [
  { id: "l1", from: "person", text: "can you find somewhere for wednesday, 8 people, not loud", at: ago(29.2), about: null, card: null },
  { id: "l2", from: "nora", text: "Two that fit. Harbour Lane is the quiet one. Kiln Street is closer, but you would be shouting by nine.", at: ago(29), about: null, card: compare },
];
let progress: Progress = null;
let seq = 3;

function reply(text: string, about: AskedAbout | null): { text: string; card: PortalLine["card"] } {
  const t = text.toLowerCase();
  if (/late/.test(t)) {
    return {
      text: "This is what I would send. Say yes and it goes exactly like this.",
      card: { kind: "draft", id: `draft-${seq}`, room: rooms.hikers.name, text: `${you.name} will be about 20 minutes late on Wednesday. Start without waiting.`, sent: false },
    };
  }
  if (/why/.test(t) && /harbour/.test(t + (about?.label ?? "").toLowerCase())) {
    return { text: "Mei asked for somewhere you can hear each other, and Harbour Lane is the only one of the two with a separate room.", card: null };
  }
  if (/morning/.test(t)) return { text: "You answered me before eight on nine of the last ten days. It is a guess. Tell me if it is wrong.", card: null };
  if (/leave|peak/.test(t)) {
    const { at: when, marks } = peakMoment();
    return {
      text: "At five past twelve, the three of you together. Mei went on to Harbour Lane; you and Theo walked home.",
      card: { kind: "moment", at: when, who: null, label: "The Peak, 12:05", marks },
    };
  }
  if (/pier|nearest|harbour/.test(t)) {
    const last = sampleWeek().days[3]!.people.find((p) => p.person.id === theo.id)!.segments.at(-1)!;
    return {
      text: "Theo. He is walking there now, or has just arrived. Mei left it at two and is probably on the train to Causeway Bay.",
      card: { kind: "moment", at: last.from, who: theo.id, label: "Theo, on the way to Harbour Lane", marks: [{ person: theo, at: samplePlace("pier").at }] },
    };
  }
  if (about) return { text: "What would you like changed? I will tell you when it is.", card: null };
  return { text: "These are sample answers, so I only know a few. Try one of the suggestions above the message box.", card: null };
}

async function answer(text: string, about: AskedAbout | null) {
  const steps: NonNullable<Progress>["step"][] = /late/i.test(text) ? ["reading", "drafting", "writing"] : ["reading", "looking", "writing"];
  for (const step of steps) {
    progress = { step };
    announce("conversation");
    await pause(900);
  }
  progress = null;
  const r = reply(text, about);
  lines = [...lines, { id: `l${seq++}`, from: "nora", text: r.text, at: clockNow().toISOString(), about: null, card: r.card }];
  announce("conversation");
}

/* threads */

const roomName = (id: string | null) => Object.values(rooms).find((r) => r.id === id)?.name ?? null;

function offer(): Offer {
  const by = (option: string) => [mei, ravi, theo, you].filter((p) => sampleState.picks.get(p.id) === option);
  return {
    id: "offer-dinner",
    thread: "thread-dinner",
    question: "Which place?",
    room: rooms.hikers.name,
    open_until: at(0, 20),
    mine: sampleState.picks.get(you.id) ?? null,
    options: [
      { id: "harbour", label: "Harbour Lane", detail: "Quiet, by the pier", place: samplePlace("pier"), picked_by: by("harbour") },
      { id: "kiln", label: "Kiln Street", detail: "Closer, and louder", place: samplePlace("kiln"), picked_by: by("kiln") },
    ],
  };
}

export const sampleProposed = {
  async portalLines(): Promise<Read<PortalLine[]>> {
    return read(lines);
  },
  async progress(): Promise<Read<Progress>> {
    return { outcome: "ok", when: clockNow().toISOString(), payload: progress };
  },
  /** Records the message, then the sample answers it the way a pass would: step by step, then whole. */
  async sendMessage({ id, text, about }: { id: string; text: string; about: AskedAbout | null }): Promise<Act> {
    if (demo.offline.get()) return { outcome: "unavailable" };
    if (lines.some((l) => l.id === id)) return complete;
    lines = [...lines, { id, from: "person", text, at: clockNow().toISOString(), about, card: null }];
    announce("conversation");
    void answer(text, about);
    return complete;
  },
  async approveDraft(id: string): Promise<Act> {
    lines = lines.map((l) => (l.card?.kind === "draft" && l.card.id === id ? { ...l, card: { ...l.card, sent: true } } : l));
    announce("conversation");
    return complete;
  },

  async threadExtra(id: string): Promise<Read<ThreadExtra>> {
    if (!(id in threadRoom)) return read<ThreadExtra>(null);
    return read({
      thread: id,
      room: roomName(threadRoom[id] ?? null),
      offer: id === "thread-dinner" ? "offer-dinner" : null,
      stoppable: id === "thread-passport",
      stopped: sampleState.stopped.has(id),
      ahead: (sampleThreads().find((th) => th.id === id)?.next ?? []).flatMap((n) => (n.text && n.next_delivery_at ? [{ text: n.text, at: n.next_delivery_at }] : [])),
    });
  },
  async offer(id: string): Promise<Read<Offer>> {
    return read(id === "offer-dinner" ? offer() : null);
  },
  async pick(offerId: string, option: string): Promise<Act> {
    if (offerId !== "offer-dinner") return { outcome: "rejected", reason: "no_such_offer" };
    await pause(250);
    sampleState.picks.set(you.id, option);
    announce("offers");
    announce("conversation");
    return complete;
  },
  async stop(threadId: string): Promise<Act> {
    await pause(250);
    sampleState.stopped.add(threadId);
    announce("threads");
    return complete;
  },
  /** A sample control: another person answers the offer, so a change arrives in place. */
  theoPicks() {
    sampleState.picks.set(theo.id, "harbour");
    announce("offers");
    announce("threads");
    announce("conversation");
  },

  /** The map read, for a week around today. */
  async mapWeek(): Promise<Read<MapWeek>> {
    return read(sampleWeek());
  },
  async answerEvent(thread: string, answer: Answer): Promise<Act> {
    await pause(150);
    sampleState.answers.set(`${thread}/${you.id}`, answer);
    announce("map");
    return complete;
  },
  /** Adding to the map is telling Nora: a place is saved, and an event is a thread she then follows. */
  async addPlace({ name, note, at, room }: { name: string; note: string; at: LngLat; room: string }): Promise<Act & { id: string }> {
    await pause(250);
    const id = `place-added-${seq++}`;
    sampleState.places.push({ id, name, kind: "saved", use: null, by: [you], note: note || null, circle: roomName(room), at, radius_m: 60 });
    announce("map");
    return { ...complete, id };
  },
  async addEvent(e: { title: string; from: string; at: LngLat; spot: string; room: string; place: string | null; invited: string[] }): Promise<Act & { id: string }> {
    await pause(250);
    const id = `thread-added-${seq++}`;
    if (!e.place) sampleState.places.push({ id: `place-${id}`, name: e.spot, kind: "public", use: null, by: [], note: null, circle: null, at: e.at, radius_m: null });
    sampleState.events.push({ thread: id, title: e.title, room: e.room, from: e.from, place: e.place ?? `place-${id}`, invited: e.invited });
    threadRoom[id] = e.room;
    announce("map");
    return { ...complete, id };
  },
  async me(): Promise<Read<Me>> {
    return read({ person: you, may_manage: true, operator: true });
  },
  async roomPeople(room: string): Promise<Read<Person[]>> {
    if (room === rooms.hikers.id) return read([you, theo, mei, ravi]);
    if (room === rooms.flat.id) return read([you, theo]);
    return read<Person[]>(null);
  },
  async roomThreads(room: string): Promise<Read<string[]>> {
    return read(Object.entries(threadRoom).filter(([, r]) => r === room).map(([id]) => id));
  },
  async nora(): Promise<Read<NoraState>> {
    const evening = clockNow();
    evening.setHours(18, 0, 0, 0);
    return read({ state: "awake", doing: null, next_step: "Ask Theo about Wednesday's dinner", next_step_at: evening.toISOString() });
  },
  async doctrine(): Promise<Read<Doctrine>> {
    return read({
      sections: [
        { title: "Who she is", text: "Nora is an assistant for groups and for one person at a time. She keeps track of what is going on and follows up when she said she would." },
        { title: "How she speaks", text: "Briefly and plainly. She says when something is a guess, and she does not repeat what someone said in one room in another." },
        { title: "When she acts", text: "When someone asks her, when something she promised is due, or when something she holds changes in a way that matters to the people it concerns." },
      ],
    });
  },
  async tools(): Promise<Read<Tool[]>> {
    return read([
      { name: "Search the web", description: "Finds pages and reads them, through Nora's own fetcher." },
      { name: "Places and routes", description: "Looks up a place and how long it takes to get there." },
      { name: "Documents", description: "Writes and revises the documents shown in the portal." },
      { name: "Reminders", description: "Schedules a message for later, and withdraws it when it is no longer needed." },
      { name: "Send a message", description: "The one way she speaks, in the room she was asked in." },
    ]);
  },
  async skills(): Promise<Read<Skill[]>> {
    return read([
      { name: "Plan a group meal", when: "Someone asks for a place for several people", kind: "authored", learned_at: null, rests_on: 0, standing: null },
      { name: "Follow up a repair", when: "A repair is booked at home", kind: "authored", learned_at: null, rests_on: 0, standing: null },
      { name: "Check the trail before a hike", when: "The hikers plan a walk", kind: "learned", learned_at: ago(24 * 12), rests_on: 4, standing: "holding" },
      { name: "Ferry times to the islands", when: "Someone asks how to get to an island", kind: "learned", learned_at: ago(24 * 3), rests_on: 2, standing: "new" },
    ]);
  },
  async lessons(): Promise<Read<Lesson[]>> {
    return read([
      { text: "In Sunday hikers, ask the evening before, not the morning of: plans settle the night before.", learned_at: ago(24 * 8), from: "three plans that settled after nine at night", times_borne_out: 3 },
      { text: "Theo answers faster on WhatsApp than in the Signal group.", learned_at: ago(24 * 15), from: "answers to five reminders", times_borne_out: 5 },
    ]);
  },

  async files(): Promise<Read<FileItem[]>> {
    return read([
      { id: "file-trail", name: "peak-trail.pdf", kind: "export", size: 182_000, room: rooms.hikers.name, at: ago(20), document: "doc-hill" },
      { id: "file-boiler", name: "boiler-invoice.jpg", kind: "attachment", size: 640_000, room: rooms.flat.name, at: ago(26), document: "doc-boiler" },
      { id: "file-kyoto", name: "kyoto-days.csv", kind: "export", size: 4_100, room: null, at: ago(24 * 2), document: "doc-kyoto" },
    ]);
  },

  async clients(): Promise<Read<ClientGrant[]>> {
    return read([
      { id: "grant-cli", client: "nora on Ines's laptop", kinds: ["graph", "documents"], granted_at: ago(24 * 10), last_used: ago(5) },
    ].filter((g) => !sampleState.endedGrants.has(g.id)));
  },
  async endClient(id: string): Promise<Act> {
    sampleState.endedGrants.add(id);
    announce("you");
    return complete;
  },
  async passkeys(): Promise<Read<Passkey[]>> {
    return read([{ id: "pk-phone", label: "This phone", added_at: ago(24 * 30) }].filter((p) => !sampleState.removedPasskeys.has(p.id)));
  },
  async removePasskey(id: string): Promise<Act> {
    sampleState.removedPasskeys.add(id);
    announce("you");
    return complete;
  },
  async choices(): Promise<Read<Choices>> {
    return read({ social_reading: sampleState.socialReading });
  },
  async setSocialReading(on: boolean): Promise<Act> {
    sampleState.socialReading = on;
    announce("you");
    return complete;
  },

  /** Disputing marks the claim; forgetting hides it at once. */
  async dispute(claim: string): Promise<Act> {
    sampleState.disputed.add(claim);
    announce("you");
    return complete;
  },
  async forget(claim: string): Promise<Act> {
    sampleState.forgotten.add(claim);
    announce("you");
    return complete;
  },

  async health(): Promise<Read<Health[]>> {
    return read([
      { part: "Hearing messages", detail: "Signal, WhatsApp, Discord", state: "working", since: null },
      { part: "Remembering", detail: "The last reflection finished at 04:10", state: "working", since: null },
      { part: "Location", detail: demo.locationDown.get() ? "The service has not answered" : "Read a moment ago", state: demo.locationDown.get() ? "down" : "working", since: demo.locationDown.get() ? ago(0.2) : null },
      { part: "Sign-in", detail: "Ory", state: "working", since: null },
    ]);
  },
  async grants(): Promise<Read<Grant[]>> {
    return read([
      { person: you, action: "Manage people and access", where: "Sunday hikers" },
      { person: theo, action: "Talk with Nora", where: "Sunday hikers, Flat 12" },
      { person: mei, action: "Talk with Nora", where: "Sunday hikers" },
      { person: ravi, action: "Talk with Nora", where: "Sunday hikers" },
    ]);
  },
  async admit(name: string): Promise<Act> {
    await pause(300);
    return name.trim() ? complete : { outcome: "rejected", reason: "no_name" };
  },
};

