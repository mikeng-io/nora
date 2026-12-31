// Sample answers for the portal conversation and demo controls.
import type { Node, Root } from "../../blocks/blocks";
import type { AnswerStep, LineCard, SaidLine } from "../messages";
import { en } from "../../i18n/en";
import { t, type MessageKey } from "../../i18n";
import { ago, page, people, rooms } from "./common";
import { peakMoment } from "./days";
import { propose } from "./drafts";
import { goWith } from "./files";
import { blobs, mediaOf, type Picture } from "./pictures";
import { announce, onAnnounce, sampleState, type AddedEvent } from "./state";
import { threadRoom } from "./threads";
import { now as clockNow, nowMs } from "../../now";
import { calendar, writtenDay } from "../../time";

const { you, theo, mei, ravi } = people;

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));

/* the portal room */

type Said = { text: string; about: SaidLine["about"]; reply_to: SaidLine["reply_to"] | null; attachments: SaidLine["attachments"] };

/** A card as Nora composes one: the parts under each other, records by their ids. */
const card = (...children: Node[]): LineCard => ({ spec: { blocks: 1, root: { type: "Card", props: {}, children } satisfies Root }, blobs: blobs() });

const line = (id: string, author: SaidLine["author"], sent_at: string, text: string, more: Partial<SaidLine> = {}): SaidLine =>
  ({ id, author, sent_at, text, platform: "portal", attachments: [], reply_to: null, about: null, card: null, spoken: null, camera: null, answer: author === "person" ? { state: "answered", step: null, waits_for: null } : null, ...more });

const file = (id: string, kind: SaidLine["attachments"][number]["kind"], name: string | null, media_type: string, size: number, hash = "0".repeat(64)): SaidLine["attachments"][number] =>
  ({ id: `att-${id}`, kind, name, sent_at: ago(24), blob: { key: id, hash, media_type, size, width: null, height: null } });
const photo = (key: Picture, name: string) => file(key, "image", name, "image/png", 1_240_000, blobs().find((b) => b.key === key)!.hash);

let lines: SaidLine[] = [
  line("h1", "person", ago(24 * 10 + 2), "ravi just told me he's really going"),
  line("h2", "nora", ago(24 * 10 + 1.98), "He signed the lease this morning. February it is. I can find an evening for all of you before he leaves, when you want one."),
  line("h3", "person", ago(24 * 10 + 1.9), "not yet, let him pack first"),
  line("h4", "nora", ago(24 * 10 + 1.88), "Then I'll leave it until you say."),
  line("h5", "person", ago(24 * 4 + 1), "can you put sunday's walk in one page, last time everyone asked me the same thing"),
  line("h6", "nora", ago(24 * 4 + 0.9), "Done. The way up, who brings what, and when you should be back down.", { card: card({ type: "Open", props: { kind: "document", id: "doc-hill" } }) }),
  line("v1", "person", ago(24 * 3 + 1), "", { attachments: [file("file-tune", "voice", null, "audio/wav", 16_044)] }),
  line("v2", "nora", ago(24 * 3 + 0.9), "I heard it: two notes and no words. Did you mean to say something?"),
  line("h7", "person", ago(24 * 2 + 3), "how many days in kyoto are still empty"),
  line("h8", "nora", ago(24 * 2 + 2.9), "Two of the five. Day three has only the tram, and day one is the river and an early night.", {
    card: card(
      { type: "Chart", props: { kind: "bar", caption: "Hours already planned, day by day", unit: "h", data: ([["Day 1", 2], ["Day 2", 6], ["Day 3", 3], ["Day 4", 5], ["Day 5", 4]] as const).map(([label, value]) => ({ label, value })) } },
      { type: "Open", props: { kind: "document", id: "doc-kyoto" } },
    ),
  }),
  line("l1", "person", ago(29.2), "can you find somewhere for wednesday, 8 people, not loud. last time looked like this", { attachments: [photo("street", "the street.png"), photo("harbour", "the harbour.png"), file("file-kyoto", "file", "who is coming.csv", "text/csv", 4_100)] }),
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
/** She takes one message after the other, each in a turn of its own. */
let turns: Promise<void> = Promise.resolve();
let seq = 5;

const SUGGESTED = (Object.keys(en) as MessageKey[]).filter((k) => k.startsWith("talk.suggest."));
/** What was asked, in English when it is one of the suggestions in another language. */
function inEnglish(text: string): string {
  const key = SUGGESTED.find((k) => t(k) === text);
  return key ? en[key] : text;
}

/** An event asked for in the words that the map writes, which is all that Nora is told of it. */
function eventIn(said: string): AddedEvent | null {
  for (const key of ["add.message", "add.messageAlone"] as const) {
    const m = new RegExp(`^${t(key).replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{(\w+)\}/g, "(?<$1>.+?)")}$`).exec(said)?.groups;
    const date = m && [0, 1, 2, 3].map((d) => calendar.dateAt(nowMs() + d * 86_400_000)).find((d) => writtenDay(d, true) === m.day), room = Object.values(rooms).find((r) => r.name === m?.room);
    if (!m || !date || !room) continue;
    const [from, to] = [m.from!, m.to!].map((time) => new Date(calendar.instant(date, time)).toISOString()) as [string, string];
    return { thread: `thread-added-${seq++}`, title: m.title!, room: room.id, from, to, where: m.where!, invited: [you, theo, mei, ravi].filter((p) => m.names?.includes(p.name)).map((p) => p.id) };
  }
  return null;
}

function reply({ text, about, reply_to, attachments }: Said, own: string): { text: string; card?: LineCard } {
  const event = eventIn(text);
  if (event) {
    sampleState.events.push(event);
    threadRoom[event.thread] = event.room;
    announce("threads");
    return { text: event.invited.length ? "I have it. I will ask them, and tell you who comes." : "I have it, and I will remind you.", card: card({ type: "Open", props: { kind: "thread", id: event.thread } }) };
  }
  const answers = reply_to ? reply_to.part ?? lines.find((l) => l.id === reply_to.message_id)?.text ?? "" : "";
  const asked = inEnglish(text).toLowerCase();
  if (/late/.test(asked)) {
    propose(`I'll be about ${/half/.test(asked) ? "half an hour" : "20 minutes"} late on Wednesday. Start without waiting.`, own);
    return { text: "This is what I would send. Say yes and it goes exactly like this." };
  }
  if (/why/.test(asked) && /harbour/.test(asked + `${about?.name ?? ""} ${answers}`.toLowerCase())) {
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
  if (attachments.length) return { text: attachments.length > 1 ? `I have all ${attachments.length} of them, in the order you sent them.` : "I have it." };
  if (reply_to) return { text: "I said that from what the room told me. Open the thread and you can see each line it rests on." };
  if (about) return { text: "What would you like changed? I will tell you when it is." };
  return { text: "These are sample answers, so I only know a few. Try one of the suggestions above the message box." };
}

/** Without a model she takes nothing up. What waits for one is answered once she runs with it. */
const lacks = () => (sampleState.lacksModel ? "model" as const : null);
const hasModel = () => new Promise<void>((go) => { const look = () => { if (!lacks()) { off(); go(); } }, off = onAnnounce(look); look(); });

const stands = (id: string, state: NonNullable<SaidLine["answer"]>["state"], step: AnswerStep | null = null) => { lines = lines.map((l) => (l.id === id ? { ...l, answer: { state, step, waits_for: null } } : l)); announce("conversation"); };

async function answer(said: Said, own: string) {
  // That something is for another room is known only once it is written.
  const steps: AnswerStep[] = /late/i.test(inEnglish(said.text)) ? ["reading", "looking", "writing", "drafting", "writing"] : ["reading", "looking", "writing"];
  await hasModel();
  await pause(900);
  stands(own, "working");
  // She may let a thank-you stand.
  if (/^(thanks|thank you|ok|多謝|谢谢)\W*$/i.test(said.text.trim())) {
    await pause(1500);
    stands(own, "ended");
    return;
  }
  for (const step of steps) {
    stands(own, "working", step);
    await pause(1500);
  }
  const { text, ...more } = reply(said, own);
  lines = [...lines, line(`l${seq++}`, "nora", clockNow().toISOString(), text, more)];
  stands(own, "answered");
  sampleState.answered = true;
  announce("manage");
}

/** A page of the room, newest first, back from a line. */
export function sampleLines(cursor: string | null) {
  const end = cursor ? lines.findIndex((l) => l.id === cursor) : lines.length;
  const from = Math.max(0, end - PAGE);
  return { ...page(lines.slice(from, end).reverse(), "said_newest"), next_cursor: from > 0 ? lines[from]!.id : null };
}

/** Records the message once, then the sample answers it the way a pass would: step by step, then whole. */
export function sampleSay({ id, text, about = null, reply_to = null, attachments: named = [] }: { id: string; text: string; attachments?: Parameters<typeof goWith>[0] } & Partial<Omit<Said, "attachments">>): { line: string; at: string } | null {
  const own = `said-${id}`;
  const had = lines.find((l) => l.id === own);
  if (had) return { line: own, at: had.sent_at };
  const at = clockNow().toISOString(), attachments = goWith(named, at);
  if (!attachments) return null;
  lines = [...lines, line(own, "person", at, text, { about, reply_to, attachments, answer: { state: "waiting", step: null, waits_for: lacks() } })];
  announce("conversation");
  turns = turns.then(() => answer({ text, about, reply_to, attachments }, own));
  return { line: own, at };
}

/** Records what was said aloud in the sample's call, or with null what she wrote during it. */
export function sampleSpoken(by: SaidLine["author"], text: string, spoken: SaidLine["spoken"] = "settled") {
  lines = [...lines, line(`spoken-${seq++}`, by, clockNow().toISOString(), text, { spoken, answer: null })];
  announce("conversation");
}

/* threads */

export const sampleProposed = {
  /** A sample control: another person answers the offer, so a change arrives in place. */
  theoPicks() {
    sampleState.picks.set(`offer-dinner/${theo.id}`, "harbour");
    announce("offers");
  },
};
