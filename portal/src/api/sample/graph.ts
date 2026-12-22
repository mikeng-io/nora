// Half a year of what Nora would hold about the sample's people, told from ./plots.ts with a fixed
// seed: every message, what was worked out from it, what she took it to mean and what became of it.
import { now as clockNow } from "../../now";
import type { GraphLine, GraphRow, GraphRows, Person } from "../proposed";
import { HOUR, people, rooms } from "./common";
import { samplePlace } from "./days";
import { claims, documents } from "./merged";
import { CHATTER, LASTING, PLOTS, type Line, type Plot } from "./plots";
import { sampleThreads, threadRoom } from "./threads";

const DAY = 24 * HOUR;
const WEEKS = 26;
const PAGE = 500;
const nora: Person = { id: "nora", name: "Nora" };
const { you, theo, mei, ravi } = people;
const LETTER: Record<string, Person> = { I: you, T: theo, M: mei, R: ravi, N: nora };
const IN_ROOM = { hikers: [you, theo, mei, ravi], flat: [you, theo] };

/** The same numbers every time, so an address of a row holds. */
function dice(seed: number) {
  const next = () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let r = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
  const between = (a: number, b: number) => a + next() * (b - a);
  const pick = <T>(from: readonly T[]): T => from[Math.floor(next() * from.length)]!;
  const mixed = <T>(from: readonly T[]) => from.map((v) => [next(), v] as const).sort((a, b) => a[0] - b[0]).map(([, v]) => v);
  return { next, between, pick, mixed };
}

/** A sentence of hers, where people themselves write as they please. */
const capital = (s: string) => (s.charAt(0).toUpperCase() + s.slice(1)).replace(/\b(mon|tues|wednes|thurs|fri|satur|sun)day/g, (d) => d.charAt(0).toUpperCase() + d.slice(1));
type New = Partial<GraphRow> & Pick<GraphRow, "kind" | "form" | "text">;

function tell(now: Date): GraphRow[] {
  const { next, between, pick, mixed } = dice(20_27);
  const rows: GraphRow[] = [];
  const midnight = new Date(now).setHours(0, 0, 0, 0);
  const first = midnight - WEEKS * 7 * DAY;
  let seq = 0;
  const add = (row: New, at?: number): GraphRow => {
    const made: GraphRow = {
      id: row.id ?? `row-${(seq++).toString(36)}`, by: null, room: null, reasoning: null, confidence: null, state: null, due_at: null, ended_at: null, ending: null, page: null, lines: [],
      at: at === undefined ? null : new Date(at).toISOString(), ...row,
    };
    rows.push(made);
    return made;
  };
  const line = (as: GraphLine["as"], ...to: (GraphRow | undefined)[]): GraphLine[] => to.flatMap((r) => (r ? [{ to: r.id, as }] : []));
  const when = (r: GraphRow) => Date.parse(r.at!);

  /* What is simply there: people, rooms, places, topics and documents. */
  const thing = (id: string, form: GraphRow["form"], text: string, page: GraphRow["page"] = null) => add({ id, kind: "entity", form, text, page });
  for (const p of Object.values(people)) thing(p.id, "person", p.name, { kind: "person", id: p.id });
  thing(nora.id, "nora", nora.name);
  const room = { hikers: thing(rooms.hikers.id, "room", rooms.hikers.name, { kind: "room", id: rooms.hikers.id }), flat: thing(rooms.flat.id, "room", rooms.flat.name, { kind: "room", id: rooms.flat.id }) };
  const places = Object.fromEntries(["kiln", "pier", "pitch", "peak", "studio", "coffee", "noodles", "flat"].map((k) => { const p = samplePlace(k); return [k, thing(p.id, "place", p.name, { kind: "place", id: p.id })]; }));
  const topics = Object.fromEntries(PLOTS.map((p) => [p.topic, thing(`topic-${p.topic.toLowerCase().replace(/\W+/g, "-")}`, "topic", p.topic)]));
  const byId = (id: string) => rows.find((r) => r.id === id);

  /* Talk: some words close together, which code then reads as one conversation. */
  const say = (where: "hikers" | "flat", lines: [Person, string][], at: number): { said: GraphRow[]; as: GraphRow; end: number } => {
    let t = at, before: GraphRow | undefined;
    const said = lines.map(([by, text]) => {
      const made: GraphRow = add({ kind: "item", form: by === nora ? "sent" : "message", text, by, room: rooms[where], lines: before && next() < 0.3 ? line("answers", before) : [] }, t);
      if (by !== nora && next() < 0.16) add({ kind: "item", form: "reaction", text: pick(["😂", "❤️", "👍", "😭", "🔥", "🥹"]), by: pick(IN_ROOM[where].filter((p) => p !== by)), room: rooms[where], lines: line("answers", made) }, t + between(0.2, 9) * 60_000);
      if (by !== nora && next() < 0.05) add({ kind: "item", form: "photo", text: pick(["A photo of the sky from the path", "A photo of a very small dog", "A photo of someone's dinner", "A blurry photo of all four of them", "A photo of the harbour in the rain"]), by, room: rooms[where] }, t + 40_000);
      before = made;
      t += between(0.3, next() < 0.15 ? 38 : 5) * 60_000;
      return made;
    });
    if (said.length < 2) return { said, end: t, as: said[0]! };
    const names = [...new Set(lines.map(([by]) => (by === you ? "you" : by.name)))];
    return { said, end: t, as: add({ kind: "aggregate", form: "exchange", text: `${capital(new Intl.ListFormat("en").format(names))} talked for ${Math.max(2, Math.round((t - at) / 60_000))} minutes`, room: rooms[where], lines: [...line("cites", ...said), ...line("about", room[where])] }, t) };
  };

  const talks: Record<string, GraphRow[]> = {};
  const held: GraphRow[] = [];
  function matter(plot: Plot, start: number) {
    const order = mixed(IN_ROOM[plot.room]);
    if (/\{1\}/.test(plot.holds.join() + plot.means)) order.sort((a, b) => Number(a === you) - Number(b === you));
    const slots = Object.fromEntries(Object.entries(plot.slots).map(([k, v]) => [k, pick(v)]));
    const fill = (text: string, own: boolean) => text.replace(/\{(\w+)\}/g, (_, k: string) => {
      const person = order[(Number(k[0]) - 1) % order.length];
      if (!/^\d/.test(k)) return slots[k]!;
      return own && person === you ? (k.endsWith("s") ? "your" : "you") : k.endsWith("s") ? `${person!.name}'s` : person!.name;
    });
    const speak = ([who, ...forms]: Line): [Person, string] => [LETTER[who] ?? order[(Number(who) - 1) % order.length]!, fill(pick(forms), false)];
    const span = plot.days * DAY * between(0.8, 1.25);
    const cut = Math.max(2, Math.ceil(plot.said.length * 0.6));
    const about = [topics[plot.topic], plot.place ? places[plot.place] : undefined, room[plot.room]];
    const own = { room: rooms[plot.room] };

    const one = say(plot.room, plot.said.slice(0, cut).map(speak), start);
    const two = plot.said.length > cut ? say(plot.room, plot.said.slice(cut).map(speak), start + span * between(0.16, 0.34)) : null;
    const settled = two?.end ?? one.end;
    const looked = plot.looked ? add({ kind: "item", form: "lookup", text: capital(fill(plot.looked, true)), by: nora, ...own }, one.end + between(1, 9) * 60_000) : undefined;
    const past = (talks[plot.topic] ??= []);
    const counted = plot.counted && past.length > 2 ? add({ kind: "aggregate", form: "count", text: capital(fill(plot.counted, true)), ...own, lines: [...line("cites", ...past.slice(-7), one.as), ...line("about", topics[plot.topic])] }, one.end + 60_000) : undefined;
    past.push(one.as, ...(two ? [two.as] : []));

    const beliefs = plot.holds.map(([reasoning, confidence, text], i) => {
      const at = Math.max(settled, looked ? when(looked) : 0) + (i + 1) * between(1, 3) * 60_000;
      const words = [...one.said, ...(i === 0 ? two?.said ?? [] : [])];
      const from = reasoning === "told" ? mixed(words).slice(0, 3) : [counted ?? one.as, reasoning === "deduced" ? looked : two?.as, words[i % words.length]];
      return add({
        kind: "claim", form: reasoning === "abduced" ? "guess" : "situation", text: capital(fill(text, true)), ...own, reasoning, confidence, state: "settled",
        lines: [...line("cites", ...from), ...(i > 0 && next() < 0.35 ? line("draws_on", held.findLast((b) => when(b) < at)) : []), ...line("about", ...about.slice(0, 2))],
      }, at);
    });
    held.push(...beliefs);

    const how = next();
    const ending = how < 0.84 ? "achieved" : how < 0.93 ? "dropped" : how < 0.97 ? "leaked" : "unknown";
    const over = start + span;
    const closing = ending === "achieved" ? speak(plot.end) : ending === "dropped" ? [order[0]!, pick(["actually, let's leave it this time", "never mind, it sorted itself out", "forget it, too much going on"])] as [Person, string] : null;
    const last = closing ? say(plot.room, [closing, ...(next() < 0.4 ? [[order[1 % order.length]!, pick(["❤️", "same time next month?", "told you", "proud of us"])] as [Person, string]] : [])], over) : null;
    const goal = add({
      kind: "intention", form: "achieve", text: capital(fill(plot.means, true)), by: nora, ...own, state: "settled", ending, ended_at: new Date(over).toISOString(),
      lines: [...line("rests_on", ...beliefs, counted), ...line("closed_by", last?.said[0]), ...line("about", ...about)],
    }, Math.max(...beliefs.map(when)) + 2 * 60_000);
    plot.steps.forEach((text, i) => {
      const due = when(goal) + (over - when(goal)) * ((i + 1) / (plot.steps.length + 1));
      const sent = ending === "dropped" && i > 0 ? null : i === 0 && plot.looked
        ? add({ kind: "item", form: "lookup", text: capital(fill(plot.looked, true)), by: nora, ...own }, due)
        : add({ kind: "item", form: "sent", text: fill(pick(plot.told), false), by: nora, ...own }, due);
      add({ kind: "intention", form: "achieve", text: capital(fill(text, true)), by: nora, ...own, state: "settled", ending: sent ? "achieved" : "dropped", due_at: new Date(due).toISOString(), ended_at: new Date(due).toISOString(), lines: [...line("serves", goal), ...line("closed_by", sent ?? undefined)] }, when(goal) + 60_000);
    });
    for (const b of beliefs) b.ended_at = new Date(over).toISOString();
    if (plot.topic === "Sunday walks" && ending === "achieved") walk(over, slots.hill!, order);
  }

  /** Who arrived and left, for those who share where they are, and that they were together. */
  function walk(over: number, hill: string, order: Person[]) {
    const went = order.filter((p) => p !== ravi).slice(0, 3);
    const day = new Date(over).setHours(9, 0, 0, 0);
    const seen = went.flatMap((by) => [["set out for", 0], ["reached the top of", 2.1], ["came down from", 4.3]].map(([did, h]) =>
      add({ kind: "item", form: "movement", text: `${by === you ? "You" : by.name} ${did} ${hill}`, by }, day + (Number(h) + next() * 0.4) * HOUR)));
    add({ kind: "aggregate", form: "outing", text: `${capital(new Intl.ListFormat("en").format(went.map((p) => (p === you ? "you" : p.name))))} walked ${hill} together`, lines: [...line("cites", ...seen), ...line("about", places.peak, topics["Sunday walks"])] }, day + 5 * HOUR);
  }

  for (const plot of PLOTS) {
    for (let day = between(0, plot.every * 0.6); day + plot.days < WEEKS * 7 - 6; day += plot.every * between(0.8, 1.2)) {
      matter(plot, first + Math.floor(day) * DAY + (plot.hour + between(-1.5, 1.5)) * HOUR);
    }
  }
  for (let day = 0; day < WEEKS * 7; day++) {
    const talksToday = 1 + Math.floor(next() * 3);
    for (let i = 0; i < talksToday; i++) {
      const c = pick(CHATTER);
      const order = mixed(IN_ROOM[c.room]);
      say(c.room, c.said.map(([who, ...forms]) => [order[(Number(who) - 1) % order.length]!, pick(forms)]), first + day * DAY + pick([7.6, 8.4, 12.8, 13.2, 18.5, 20.2, 21.6, 22.8, 23.4]) * HOUR + next() * HOUR);
    }
    const weekend = [0, 6].includes(new Date(first + day * DAY).getDay());
    if (!weekend) {
      for (const [by, to, out, back] of [[theo, "his office", 8.6, 18.4], [mei, "her studio", 10.6, 19.5]] as const) {
        add({ kind: "item", form: "movement", text: `${by.name} arrived at ${to}`, by }, first + day * DAY + (out + next()) * HOUR);
        add({ kind: "item", form: "movement", text: `${by.name} left ${to}`, by }, first + day * DAY + (back + next() * 1.4) * HOUR);
      }
    }
    if (day % 9 === 4) add({ kind: "item", form: "notice", text: pick(["Rain is expected from two in the afternoon", "The boat times change on Monday", "Strong wind on the hills until evening", "The noodle place is shut this week", "The night bus takes another way until Friday"]) }, first + day * DAY + 7 * HOUR);
  }

  /* What only holds after many days. */
  const exchanges = rows.filter((r) => r.form === "exchange");
  for (const l of LASTING) {
    const at = first + between(0.42, 0.93) * WEEKS * 7 * DAY;
    const where = l.about === "flat" ? "flat" : "hikers";
    const from = mixed(exchanges.filter((r) => r.room?.id === rooms[where].id && when(r) < at)).slice(0, 14);
    const counted = add({ kind: "aggregate", form: "count", text: l.counted, room: rooms[where], lines: line("cites", ...from) }, at - 20 * 60_000);
    held.push(add({ kind: "claim", form: l.form, text: l.text, room: rooms[where], reasoning: l.reasoning, confidence: l.confidence, state: l.disputed ? "disputed" : "current", lines: [...line("cites", counted, ...from.slice(0, 3)), ...line("about", l.about === "you" ? byId(you.id) : l.about === "nora" ? byId(nora.id) : room[where])] }, at));
  }

  /* What she believes about whoever is signed in, as the page You lists it. A private talk is there without its words. */
  const mine = new Map<string, GraphRow>();
  for (const c of claims(now).payload!.items) {
    const own = c.from_direct_room ? null : Object.values(rooms).find((r) => r.name === c.room) ?? null;
    const from = c.sources.map((s, i) => add(
      { id: `${c.id}-from-${i + 1}`, text: own ? s.text : null, room: own, ...(s.said_by ? { kind: "item", form: "message", by: you } : { kind: "aggregate", form: "count" }) },
      Date.parse(s.said_at) - 60_000,
    ));
    // What was said stays; what she made of it is gone at once when the one it is about says it is wrong.
    if (c.state === "disputed") continue;
    mine.set(c.id, add({
      id: c.id, kind: "claim", form: c.part, text: c.text ?? null, room: own, reasoning: c.reasoning ?? null, confidence: c.part === "guess" ? "low" : c.reasoning === "told" ? "high" : "medium",
      state: "current", lines: [...line("cites", ...from), ...line("about", byId(you.id))],
    }, Date.parse(c.asserted_at)));
  }
  for (let day = 3; day < WEEKS * 7 - 2; day += between(1, 5)) {
    const at = first + (Math.floor(day) + between(0.32, 0.96)) * DAY;
    add({ kind: "item", form: "message", text: null, by: you }, at);
    add({ kind: "item", form: "sent", text: null, by: nora }, at + 40_000);
  }

  for (const d of documents(now).payload!.items) {
    const page = add({ id: d.id, kind: "entity", form: "document", text: d.title, page: { kind: "document", id: d.id } });
    const own = Object.values(rooms).find((r) => r.name === d.room) ?? null;
    const wrote = add({ kind: "item", form: "sent", text: own ? `I put it on one page: ${d.title}.` : null, by: nora, room: own }, Date.parse(d.created_at));
    add({ kind: "aggregate", form: "deed", text: `Wrote “${d.title}”`, by: nora, room: own, lines: [...line("cites", wrote), ...line("about", page)] }, Date.parse(d.created_at) + 60_000);
  }

  open(now, { add, line, room, places, topics, mine });
  return rows.filter((r) => !r.at || Date.parse(r.at) <= now.getTime()).map((r) => ({ ...r, lines: r.lines.slice(0, 32) }));
}

type Hand = {
  add: (row: New, at?: number) => GraphRow; line: (as: GraphLine["as"], ...to: (GraphRow | undefined)[]) => GraphLine[];
  room: Record<"hikers" | "flat", GraphRow>; places: Record<string, GraphRow>; topics: Record<string, GraphRow>; mine: Map<string, GraphRow>;
};

/** More of what the open matters came from than their pages show: who said it how many hours ago, what was counted and looked up. */
const BEFORE: Record<string, { topic: string; place?: string; said: [Person, number, string][]; counted?: [number, string]; looked?: [number, string]; draws?: string }> = {
  "thread-dinner": {
    topic: "Eating out", place: "pier",
    said: [[ravi, 216, "kiln street was so loud last time i lip-read the whole evening"], [theo, 52, "wednesday then? all of us and the cousins, so eight"], [ravi, 51, "eight. somebody book something"], [mei, 45, "i can do any time after six"]],
    counted: [49, "Noise came up in three of your last four dinners"], looked: [29.5, "Looked up quiet places that seat eight"],
  },
  "thread-football": { topic: "Football", place: "pitch", said: [[mei, 48, "who's in goal this time"], [ravi, 47, "not me. fine, me"]], counted: [46, "Football has been short of players three times out of five"] },
  "thread-print": { topic: "Print nights", place: "studio", said: [[theo, 69, "will there be the good tea"], [mei, 68, "bell is still broken, shout"]] },
  "thread-passport": { topic: "When someone is away", said: [], draws: "claim-kyoto" },
  "thread-boiler": { topic: "Repairs at home", place: "flat", said: [[you, 53, "the boiler went off again in the night"], [theo, 52, "third time this month. calling someone"]], counted: [51, "The boiler has gone off three times this month"], looked: [30, "Looked up what a leaking pressure valve costs"] },
  "thread-taipei": { topic: "Ravi's move", said: [[mei, 239, "no. i refuse"], [you, 238, "one last big walk before you go, promise"]] },
};

/** The matters that are open now, exactly as the page Threads has them, with what they came from. */
function open(now: Date, { add, line, room, places, topics, mine }: Hand) {
  for (const th of sampleThreads(now)) {
    const where = threadRoom[th.id] === rooms.flat.id ? "flat" : threadRoom[th.id] ? "hikers" : null;
    const own = { room: where && rooms[where] };
    const more = BEFORE[th.id];
    const ago = (hours: number) => now.getTime() - hours * HOUR;
    const about = [more && topics[more.topic], more?.place ? places[more.place] : undefined, where ? room[where] : undefined];
    const said = (more?.said ?? []).map(([by, h, text]) => add({ kind: "item", form: "message", text, by, ...own }, ago(h)));
    const told = th.rests_on.filter((r) => r.by).map((r) => add({ kind: "item", form: "message", text: own.room ? r.text!.replace(/^“|”$/g, "") : null, by: r.by!, ...own }, Date.parse(r.at!)));
    const looked = more?.looked && add({ kind: "item", form: "lookup", text: more.looked[1], by: nora, ...own }, ago(more.looked[0]));
    // Nothing rests on what was only said after it.
    const words = [...said, ...told].sort((a, b) => a.at!.localeCompare(b.at!));
    const by = (at: number) => words.filter((w) => Date.parse(w.at!) < at);
    const counted = more?.counted && add({ kind: "aggregate", form: "count", text: more.counted[1], ...own, lines: line("cites", ...by(ago(more.counted[0]))) }, ago(more.counted[0]));
    const beliefs = th.rests_on.filter((r) => !r.by).map((r) => {
      const guess = r.reasoning === "abduced";
      return add({
        kind: "claim", form: guess ? "guess" : "fact", text: r.text ?? null, ...own, reasoning: guess ? "abduced" : "told", confidence: guess ? "low" : "high", state: "current",
        lines: [...line("cites", ...(guess ? [counted || undefined] : [looked || undefined]), by(Date.parse(r.at!)).at(-1)), ...line("about", about[1])],
      }, Date.parse(r.at!));
    });
    // Its page may show what it came to rest on later, after it was revised, so it stands after all of that.
    const from = [...beliefs, ...told, counted, looked].flatMap((r) => (r ? [Date.parse(r.at!)] : []));
    const since = Math.max(Date.parse(th.asserted_at ?? th.changed_at), ...from) + 60_000;
    const anchor = add({
      id: th.id, kind: th.kind === "intention" ? "intention" : "claim", form: th.kind === "intention" ? "achieve" : "situation", text: th.text ?? null, by: th.kind === "intention" ? nora : null, ...own,
      reasoning: th.kind === "intention" ? null : "told", confidence: th.kind === "intention" ? null : "high",
      state: th.kind === "intention" ? th.state : "current", due_at: th.next_delivery_at ?? null, ended_at: th.ended_at ?? null, ending: th.ending as GraphRow["ending"] ?? null, page: { kind: "thread", id: th.id },
      lines: [
        ...(th.kind === "intention" ? [...line("rests_on", ...beliefs, counted || undefined, ...told), ...line("draws_on", more?.draws ? mine.get(more.draws) : undefined)] : line("cites", ...by(since), counted || undefined, looked || undefined)),
        ...line("about", ...about),
      ],
    }, since);
    th.next.forEach((step, i) => add({
      id: `${th.id}-step-${i + 1}`, kind: "intention", form: "achieve", text: step.text ?? null, by: nora, ...own, state: "open", due_at: step.next_delivery_at ?? null, page: { kind: "thread", id: th.id },
      lines: line(th.kind === "intention" ? "serves" : "rests_on", anchor),
    }, since + (1 + i) * 60_000));
  }
}

let whole: GraphRow[] = [];
/** A page of rows, newest first; what is simply there comes before what happened. */
export function graphRows(cursor: string | null): GraphRows {
  if (!cursor) whole = tell(clockNow()).sort((a, b) => (b.at ?? "9").localeCompare(a.at ?? "9"));
  const from = Number(cursor ?? 0);
  const to = from + PAGE;
  return { items: whole.slice(from, to), order: "newest", complete: true, next_cursor: to < whole.length ? String(to) : null };
}
