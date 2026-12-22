// Sample answers for what the API does not serve yet (see ../proposed.ts).
import type {
  Act, Answer, Holdings, HoldingsAsked, HoldingWhole, LngLat, Person, AskedAbout, Choices, ClientGrant, Doctrine, Draft, FileItem, Grant, Health, Lesson, Look, MapWeek, NoraState,
  Offer, Passkey, Progress, Read, Skill, ThreadExtra, Tool,
} from "../proposed";
import type { Node, Root } from "../../blocks/blocks";
import type { Extras, SaidLine } from "../messages";
import { en } from "../../i18n/en";
import { t, type MessageKey } from "../../i18n";
import { demo } from "../demo";
import { ago, at, page, people, rooms } from "./common";
import { peakMoment, samplePlace, sampleWeek } from "./days";
import { blobs, mediaOf } from "./pictures";
import { announce, sampleState } from "./state";
import { threadRoom } from "./threads";
import { now as clockNow } from "../../now";

const { you, theo, mei, ravi } = people;

function read<T>(payload: T | null): Read<T> {
  return { outcome: payload === null ? "nothing_found" : "ok", when: clockNow().toISOString(), payload };
}

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
const complete: Act = { outcome: "complete" };

/* the portal room */

type Said = { text: string; about: AskedAbout | null; reply_to: SaidLine["reply_to"] | null };

/** A card as Nora composes one: the parts under each other, records by their ids. */
const card = (...children: Node[]): NonNullable<Extras["card"]> => ({ spec: { blocks: 1, root: { type: "Card", props: {}, children } satisfies Root }, blobs: blobs() });

const line = (id: string, said_by: SaidLine["said_by"], said_at: string, text: string, more: Partial<SaidLine> = {}): SaidLine =>
  ({ id, said_by, said_at, text, platform: "portal", person_id: said_by === "person" ? you.id : null, attachments: [], reply_to: null, answer: said_by === "person" ? { state: "answered" } : null, ...more });

let lines: SaidLine[] = [
  line("h1", "person", ago(24 * 10 + 2), "ravi just told me he's really going"),
  line("h2", "nora", ago(24 * 10 + 1.98), "He signed the lease this morning. February it is. I can find an evening for all of you before he leaves, when you want one."),
  line("h3", "person", ago(24 * 10 + 1.9), "not yet, let him pack first"),
  line("h4", "nora", ago(24 * 10 + 1.88), "Then I'll leave it until you say."),
  line("h5", "person", ago(24 * 4 + 1), "can you put sunday's walk in one page, last time everyone asked me the same thing"),
  line("h6", "nora", ago(24 * 4 + 0.9), "Done. The way up, who brings what, and when you should be back down.", { card: card({ type: "Open", props: { kind: "document", id: "doc-hill" } }) }),
  line("h7", "person", ago(24 * 2 + 3), "how many days in kyoto are still empty"),
  line("h8", "nora", ago(24 * 2 + 2.9), "Two of the five. Day three has only the tram, and day one is the river and an early night.", {
    card: card(
      { type: "Chart", props: { kind: "bar", caption: "Hours already planned, day by day", unit: "h", data: ([["Day 1", 2], ["Day 2", 6], ["Day 3", 3], ["Day 4", 5], ["Day 5", 4]] as const).map(([label, value]) => ({ label, value })) } },
      { type: "Open", props: { kind: "document", id: "doc-kyoto" } },
    ),
  }),
  line("l1", "person", ago(29.2), "can you find somewhere for wednesday, 8 people, not loud"),
  line("l2", "nora", ago(29), "Two that fit. Harbour Lane is the quiet one. Kiln Street is closer, but you would be shouting by nine.", {
    card: card(
      { type: "Compare", props: { offer: "offer-dinner", options: [
        { id: "harbour", best: true, picture: { media: mediaOf("harbour"), alt: "The city over the harbour" }, facts: [{ label: "Noise", value: "Quiet" }, { label: "Seats", value: "Eight, inside" }, { label: "From you", value: "25 min" }] },
        { id: "kiln", picture: { media: mediaOf("street"), alt: "A narrow street under lanterns" }, facts: [{ label: "Noise", value: "Lively" }, { label: "Seats", value: "Eight, outside" }, { label: "From you", value: "12 min" }] },
      ] } },
      { type: "Map", props: { ids: ["place-pier", "place-kiln"] } },
      { type: "Open", props: { kind: "thread", id: "thread-dinner" } },
    ),
  }),
  line("l3", "person", ago(16), "remind me about the passport monday, not before"),
  line("l4", "nora", ago(15.99), "Monday at nine, with the form. Not a word before that."),
];
/** How many lines are read at once. */
const PAGE = 6;
let progress: Progress = null;
let seq = 5;
const drafts = new Map<string, Draft>();

const SUGGESTED = (Object.keys(en) as MessageKey[]).filter((k) => k.startsWith("talk.suggest."));
/** What was asked, in English when it is one of the suggestions in another language. */
function inEnglish(text: string): string {
  const key = SUGGESTED.find((k) => t(k) === text);
  return key ? en[key] : text;
}

function reply({ text, about, reply_to }: Said): { text: string; card?: Extras["card"] } {
  const answers = reply_to ? reply_to.part ?? lines.find((l) => l.id === reply_to.message_id)?.text ?? "" : "";
  const asked = inEnglish(text).toLowerCase();
  if (/late/.test(asked)) {
    const id = `draft-${seq}`;
    drafts.set(id, { id, room: rooms.hikers.name, text: `${you.name} will be about 20 minutes late on Wednesday. Start without waiting.`, state: "waiting" });
    return { text: "This is what I would send. Say yes and it goes exactly like this.", card: card({ type: "Draft", props: { id } }) };
  }
  if (/why/.test(asked) && /harbour/.test(asked + `${about?.label ?? ""} ${answers}`.toLowerCase())) {
    return { text: "Mei asked for somewhere you can hear each other, and Harbour Lane is the only one of the two with a separate room." };
  }
  if (/morning/.test(asked)) return { text: "You answered me before eight on nine of the last ten days. It is a guess. Tell me if it is wrong." };
  if (/leave|peak/.test(asked)) {
    return {
      text: "At five past twelve, the three of you together. Mei went on to Harbour Lane; you and Theo walked home.",
      card: card({ type: "Map", props: { at: peakMoment(), people: [theo.id, mei.id, you.id] } }),
    };
  }
  if (/loud|noisy|quiet/.test(asked)) return { text: "Harbour Lane is quiet, with a separate room at the back. Kiln Street is lively, and louder after eight." };
  if (/pier|nearest|harbour/.test(asked)) {
    return {
      text: "Theo. This is where he was seen last. Mei left it at two and is probably on the train to Causeway Bay.",
      card: card({ type: "Map", props: { at: clockNow().toISOString(), people: [theo.id] } }),
    };
  }
  if (reply_to) return { text: "I said that from what the room told me. Open the thread and you can see each line it rests on." };
  if (about) return { text: "What would you like changed? I will tell you when it is." };
  return { text: "These are sample answers, so I only know a few. Try one of the suggestions above the message box." };
}

const stands = (id: string, state: NonNullable<SaidLine["answer"]>["state"]) => { lines = lines.map((l) => (l.id === id ? { ...l, answer: { state } } : l)); };

async function answer(said: Said, own: string) {
  const steps: NonNullable<Progress>["step"][] = /late/i.test(inEnglish(said.text)) ? ["reading", "drafting", "writing"] : ["reading", "looking", "writing"];
  await pause(900);
  stands(own, "working");
  // She may let a thank-you stand.
  if (/^(thanks|thank you|ok|多謝|谢谢)\W*$/i.test(said.text.trim())) {
    announce("conversation");
    await pause(1500);
    stands(own, "ended");
    announce("conversation");
    return;
  }
  for (const step of steps) {
    progress = { step };
    announce("conversation");
    await pause(1500);
  }
  progress = null;
  stands(own, "answered");
  const { text, ...more } = reply(said);
  lines = [...lines, line(`l${seq++}`, "nora", clockNow().toISOString(), text, more)];
  announce("conversation");
}

/** A page of the room, newest first, back from a line. */
export function sampleLines(cursor: string | null) {
  const end = cursor ? lines.findIndex((l) => l.id === cursor) : lines.length;
  const from = Math.max(0, end - PAGE);
  return { ...page(lines.slice(from, end).reverse(), "said_newest"), next_cursor: from > 0 ? lines[from]!.id : null };
}

/** Records the message once, then the sample answers it the way a pass would: step by step, then whole. */
export function sampleSay({ id, text, about = null, reply_to = null }: { id: string; text: string } & Partial<Said>): { line: string; at: string } {
  const own = `said-${id}`;
  const had = lines.find((l) => l.id === own);
  if (had) return { line: own, at: had.said_at };
  const at = clockNow().toISOString();
  lines = [...lines, line(own, "person", at, text, { about, reply_to, answer: { state: "waiting" } })];
  announce("conversation");
  void answer({ text, about, reply_to }, own);
  return { line: own, at };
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
  async progress(): Promise<Read<Progress>> {
    return { outcome: "ok", when: clockNow().toISOString(), payload: progress };
  },
  async draft(id: string): Promise<Read<Draft>> {
    return read(drafts.get(id) ?? null);
  },
  /** Sends exactly the words that were read, once. */
  async approveDraft(id: string): Promise<Act> {
    if (demo.offline.get()) return { outcome: "unavailable" };
    const draft = drafts.get(id);
    if (draft?.state !== "waiting") return { outcome: "rejected", reason: "not_waiting" };
    drafts.set(id, { ...draft, state: "sent" });
    announce("conversation");
    return complete;
  },

  async threadExtra(id: string): Promise<Read<ThreadExtra>> {
    if (!(id in threadRoom)) return read<ThreadExtra>(null);
    return read({
      thread: id,
      offer: id === "thread-dinner" ? "offer-dinner" : null,
      stoppable: id === "thread-passport",
      stopped: sampleState.stopped.has(id),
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

  /** What Nora holds, told only when somebody asks for it. */
  async holdings(asked: HoldingsAsked): Promise<Read<Holdings>> {
    const { holdings } = await import("./graph");
    await pause(120);
    return read(holdings(asked));
  },
  async holdingWords(unit: string, ids: string[]): Promise<Read<Holdings>> {
    const { holdingWords } = await import("./graph");
    await pause(120);
    return read(holdingWords(unit, ids));
  },
  async holding(id: string): Promise<Read<HoldingWhole>> {
    const { holding } = await import("./graph");
    await pause(120);
    return read(holding(id));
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
  /** Adding an event is a message to Nora. She takes it, sets it up a moment later and says so. */
  async addEvent(e: { text: string; title: string; from: string; to: string; at: LngLat; spot: string; room: string; place: string | null; invited: string[] }): Promise<Act> {
    await pause(250);
    lines = [...lines, line(`l${seq++}`, "person", clockNow().toISOString(), e.text)];
    announce("conversation");
    void pause(2500).then(() => {
      const id = `thread-added-${seq++}`;
      if (!e.place) sampleState.places.push({ id: `place-${id}`, name: e.spot, kind: "public", use: null, by: [], note: null, circle: null, at: e.at, radius_m: null });
      sampleState.events.push({ thread: id, title: e.title, room: e.room, from: e.from, to: e.to, place: e.place ?? `place-${id}`, invited: e.invited });
      threadRoom[id] = e.room;
      lines = [...lines, line(`l${seq++}`, "nora", clockNow().toISOString(), e.invited.length ? "It is on the map, and I have asked them." : "It is on the map.", { card: card({ type: "Open", props: { kind: "thread", id } }) })];
      announce("map");
      announce("conversation");
    });
    return complete;
  },
  async people(): Promise<Read<Person[]>> {
    return read([you, theo, mei, ravi]);
  },
  async looks(): Promise<Read<{ person: string; look: Look }[]>> {
    return read([...sampleState.looks].map(([person, look]) => ({ person, look })));
  },
  async setLook(look: Look): Promise<Act> {
    sampleState.looks.set(you.id, look);
    announce("people");
    return complete;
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
      { id: "grant-cli", client: "nora on Ines's laptop", kinds: ["graph", "files"], granted_at: ago(24 * 10), last_used: ago(5) },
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

