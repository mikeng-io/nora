// A year of what Nora would hold about the sample's people, told from ./plots.ts with a fixed
// seed: every message, what was worked out from it, what she took it to mean and what became of it.
import { now as clockNow } from "../../now";
import type { Holding, HoldingLine, Holdings, HoldingsAsked, HoldingWhole, Person } from "../proposed";
import { HOUR, people, rooms, UNIT } from "./common";
import { claims, documents } from "./merged";
import { CHATTER, LASTING, PLOTS, type Line, type Plot } from "./plots";
import { onAnnounce } from "./state";
import { sampleThreads, threadRoom } from "./threads";

const DAY = 24 * HOUR;
const WEEKS = 52;
/** How often there is small talk, in turns. */
const TALK = 1;
/** As many rows as a page may hold, whatever is asked for. */
export const PAGE = 1_000;
const nora: Person = { id: "nora", name: "Nora" };
const { you, theo, mei, ravi } = people;
const LETTER: Record<string, Person> = { I: you, T: theo, M: mei, R: ravi, N: nora };
const ROOM = { hikers: { id: rooms.hikers.id, name: rooms.hikers.name }, flat: { id: rooms.flat.id, name: rooms.flat.name } };
const roomOf = (named: string | null | undefined) => Object.values(ROOM).find((r) => r.id === named || r.name === named) ?? null;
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

/** "You, Theo and Mei", at the head of a sentence. */
const named = (all: Person[]) => capital(new Intl.ListFormat("en").format(all.map((p) => (p === you ? "you" : p.name))));
/** A sentence of hers, where people themselves write as they please. */
const capital = (s: string) => (s.charAt(0).toUpperCase() + s.slice(1)).replace(/\b(mon|tues|wednes|thurs|fri|satur|sun)day/g, (d) => d.charAt(0).toUpperCase() + d.slice(1));
type New = Partial<HoldingWhole> & Pick<HoldingWhole, "kind" | "form" | "text">;
const but = (...all: Person[]) => [...new Set(all.filter((p) => p !== nora))];

function tell(now: Date): HoldingWhole[] {
  const { next, between, pick, mixed } = dice(20_27);
  const rows: HoldingWhole[] = [];
  const midnight = new Date(now).setHours(0, 0, 0, 0);
  const first = midnight - WEEKS * 7 * DAY;
  let seq = 0;
  const add = (row: New, at: number): HoldingWhole => {
    const made: HoldingWhole = {
      id: row.id ?? `row-${(seq++).toString(36)}`, by: null, people: Object.values(people).filter((p) => p.id === row.by), room: null, reasoning: null, confidence: null, state: null,
      due_at: null, ended_at: null, ending: null, lines: [], thread: null, unit: UNIT, at: new Date(at).toISOString(), ...row,
    };
    rows.push(made);
    return made;
  };
  const line = (type: HoldingLine["type"], ...to: (HoldingWhole | undefined)[]): HoldingLine[] => to.flatMap((r) => (r ? [{ type, to: r.id }] : []));
  const when = (r: HoldingWhole) => Date.parse(r.at);

  /* Talk: some words close together, which code then reads as one conversation. */
  const say = (where: "hikers" | "flat", lines: [Person, string][], at: number): { said: HoldingWhole[]; as: HoldingWhole; end: number } => {
    const room = ROOM[where];
    let t = at;
    const said = lines.map(([by, text]) => {
      const made = add({ kind: "item", form: "message", text, by: by.id, room }, t);
      if (by !== nora && next() < 0.16) add({ kind: "item", form: "reaction", text: pick(["😂", "❤️", "👍", "😭", "🔥", "🥹"]), by: pick(IN_ROOM[where].filter((p) => p !== by)).id, room }, t + between(0.2, 9) * 60_000);
      if (by !== nora && next() < 0.05) add({ kind: "item", form: "photo", text: pick(["A photo of the sky from the path", "A photo of a very small dog", "A photo of someone's dinner", "A blurry photo of all four of them", "A photo of the harbour in the rain"]), by: by.id, room }, t + 40_000);
      t += between(0.3, next() < 0.15 ? 38 : 5) * 60_000;
      return made;
    });
    if (said.length < 2) return { said, end: t, as: said[0]! };
    const people = [...new Set(lines.map(([by]) => by))];
    return { said, end: t, as: add({ kind: "aggregate", form: "exchange", text: `${named(people)} talked for ${Math.max(2, Math.round((t - at) / 60_000))} minutes`, people: but(...people), room, lines: line("cites", ...said) }, t) };
  };

  const talks: Record<string, HoldingWhole[]> = {};
  const held: HoldingWhole[] = [];
  function matter(plot: Plot, start: number) {
    const order = mixed(IN_ROOM[plot.room]);
    if (/\{1\}/.test(plot.holds.join() + plot.means)) order.sort((a, b) => Number(a === you) - Number(b === you));
    const slots = Object.fromEntries(Object.entries(plot.slots).map(([k, v]) => [k, pick(v)]));
    const fill = (text: string, own: boolean) => text.replace(/\{(\w+)\}/g, (_, k: string) => {
      const person = order[(Number(k[0]) - 1) % order.length];
      if (!/^\d/.test(k)) return slots[k]!;
      return own && person === you ? (k.endsWith("s") ? "your" : "you") : k.endsWith("s") ? `${person!.name}'s` : person!.name;
    });
    const hers = (text: string) => capital(fill(text, true));
    const speak = ([who, ...forms]: Line): [Person, string] => [LETTER[who] ?? order[(Number(who) - 1) % order.length]!, fill(pick(forms), false)];
    const span = plot.days * DAY * between(0.8, 1.25);
    const cut = Math.max(2, Math.ceil(plot.said.length * 0.6));
    const lines = plot.said.map(speak);
    const own = { room: ROOM[plot.room], people: but(...lines.map(([by]) => by)) };

    const one = say(plot.room, lines.slice(0, cut), start);
    const two = lines.length > cut ? say(plot.room, lines.slice(cut), start + span * between(0.16, 0.34)) : null;
    const settled = two?.end ?? one.end;
    const read = plot.looked ? add({ kind: "item", form: "page", text: hers(plot.looked), by: nora.id, room: own.room }, one.end + between(1, 9) * 60_000) : undefined;
    const past = (talks[plot.topic] ??= []);
    const counted = plot.counted && past.length > 2 ? add({ kind: "aggregate", form: "count", text: hers(plot.counted), ...own, lines: line("cites", ...past.slice(-7), one.as) }, one.end + 60_000) : undefined;
    past.push(one.as, ...(two ? [two.as] : []));

    const beliefs = plot.holds.map(([reasoning, confidence, text], i) => {
      const at = Math.max(settled, read ? when(read) : 0) + (i + 1) * between(1, 3) * 60_000;
      const words = [...one.said, ...(i === 0 ? two?.said ?? [] : [])];
      const from = reasoning === "told" ? mixed(words).slice(0, 3) : [counted ?? one.as, reasoning === "deduced" ? read : two?.as, words[i % words.length]];
      return add({
        kind: "claim", form: reasoning === "abduced" ? "guess" : "situation", text: hers(text), ...own, reasoning, confidence, state: "settled",
        lines: [...line("cites", ...from), ...(i > 0 && next() < 0.35 ? line("draws_on", held.findLast((b) => when(b) < at)) : [])],
      }, at);
    });
    held.push(...beliefs);

    const how = next();
    const ending = how < 0.84 ? "achieved" : how < 0.93 ? "dropped" : how < 0.97 ? "leaked" : "unknown";
    const over = start + span;
    const closing = ending === "achieved" ? speak(plot.end) : ending === "dropped" ? [order[0]!, pick(["actually, let's leave it this time", "never mind, it sorted itself out", "forget it, too much going on"])] as [Person, string] : null;
    const last = closing ? say(plot.room, [closing, ...(next() < 0.4 ? [[order[1 % order.length]!, pick(["❤️", "same time next month?", "told you", "proud of us"])] as [Person, string]] : [])], over) : null;
    const goal = add({
      kind: "intention", form: "achieve", text: hers(plot.means), ...own, state: "ended", ending, ended_at: new Date(over).toISOString(),
      lines: [...line("rests_on", ...beliefs, counted), ...line("closed_by", last?.said[0])],
    }, Math.max(...beliefs.map(when)) + 2 * 60_000);
    plot.steps.forEach((text, i) => {
      const due = when(goal) + (over - when(goal)) * ((i + 1) / (plot.steps.length + 1));
      const did = ending === "dropped" && i > 0 ? undefined : i === 0 && plot.looked
        ? add({ kind: "item", form: "page", text: hers(plot.looked), by: nora.id, room: own.room }, due)
        : add({ kind: "item", form: "message", text: fill(pick(plot.told), false), by: nora.id, room: own.room }, due);
      add({ kind: "intention", form: "achieve", text: hers(text), ...own, state: "ended", ending: did ? "achieved" : "dropped", due_at: new Date(due).toISOString(), ended_at: new Date(due).toISOString(), lines: [...line("serves", goal), ...line("closed_by", did)] }, when(goal) + 60_000);
    });
    // Of some matters nobody ever said when they were over.
    if (ending !== "unknown") for (const b of beliefs) b.ended_at = new Date(over).toISOString();
    if (plot.topic === "Sunday walks" && ending === "achieved") walk(over, slots.hill!, order);
  }

  /** Who arrived and left, for those who share where they are, and that they were together. */
  function walk(over: number, hill: string, order: Person[]) {
    const went = order.filter((p) => p !== ravi).slice(0, 3);
    const day = new Date(over).setHours(9, 0, 0, 0);
    const seen = went.flatMap((by) => [["set out for", 0], ["reached the top of", 2.1], ["came down from", 4.3]].map(([did, h]) =>
      add({ kind: "item", form: "movement", text: `${by === you ? "You" : by.name} ${did} ${hill}`, by: by.id }, day + (Number(h) + next() * 0.4) * HOUR)));
    add({ kind: "aggregate", form: "outing", text: `${named(went)} walked ${hill} together`, people: but(...went), lines: line("cites", ...seen) }, day + 5 * HOUR);
  }

  for (const plot of PLOTS) {
    for (let day = between(0, plot.every * 0.6); day + plot.days < WEEKS * 7 - 6; day += plot.every * between(0.8, 1.2)) {
      matter(plot, first + Math.floor(day) * DAY + (plot.hour + between(-1.5, 1.5)) * HOUR);
    }
  }
  for (let day = 0; day < WEEKS * 7; day++) {
    const talksToday = (1 + Math.floor(next() * 3)) * TALK;
    for (let i = 0; i < talksToday; i++) {
      const c = pick(CHATTER);
      const order = mixed(IN_ROOM[c.room]);
      say(c.room, c.said.map(([who, ...forms]) => [order[(Number(who) - 1) % order.length]!, pick(forms)]), first + day * DAY + pick([7.6, 8.4, 12.8, 13.2, 18.5, 20.2, 21.6, 22.8, 23.4]) * HOUR + next() * HOUR);
    }
    const weekend = [0, 6].includes(new Date(first + day * DAY).getDay());
    if (!weekend) {
      for (const [by, to, out, back] of [[theo, "his office", 8.6, 18.4], [mei, "her studio", 10.6, 19.5]] as const) {
        add({ kind: "item", form: "movement", text: `${by.name} arrived at ${to}`, by: by.id }, first + day * DAY + (out + next()) * HOUR);
        add({ kind: "item", form: "movement", text: `${by.name} left ${to}`, by: by.id }, first + day * DAY + (back + next() * 1.4) * HOUR);
      }
    }
    if (day % 9 === 4) add({ kind: "item", form: "notice", text: pick(["Rain is expected from two in the afternoon", "The boat times change on Monday", "Strong wind on the hills until evening", "The noodle place is shut this week", "The night bus takes another way until Friday"]) }, first + day * DAY + 7 * HOUR);
  }

  /* What only holds after many days. */
  const exchanges = rows.filter((r) => r.form === "exchange");
  for (const l of LASTING) {
    const at = midnight - between(12, 150) * DAY;
    const room = ROOM[l.about === "flat" ? "flat" : "hikers"], own = { room, people: l.about === "you" ? [you] : [] };
    const from = mixed(exchanges.filter((r) => r.room === room && when(r) < at - HOUR && when(r) > at - 90 * DAY)).slice(0, 14);
    const counted = add({ kind: "aggregate", form: "count", text: l.counted, ...own, lines: line("cites", ...from) }, at - 20 * 60_000);
    held.push(add({ kind: "claim", form: l.form, text: l.text, ...own, reasoning: l.reasoning, confidence: l.confidence, state: l.disputed ? "disputed" : "current", lines: line("cites", counted, ...from.slice(0, 3)) }, at));
  }

  /* What she believes about whoever is signed in, as the page You lists it. A private talk is there without its words. */
  const mine = new Map<string, HoldingWhole>();
  for (const c of claims(now).payload!.items) {
    const room = c.from_direct_room ? null : roomOf(c.room);
    const from = c.sources.map((s, i) => add(
      { id: `${c.id}-from-${i + 1}`, text: room ? s.text : null, room, ...(s.said_by ? { kind: "item", form: "message", by: you.id } : { kind: "aggregate", form: "count", people: [you] }) },
      Date.parse(s.said_at) - 60_000,
    ));
    // What was said stays; what she made of it is gone at once when the one it is about says it is wrong.
    if (c.state === "disputed") continue;
    mine.set(c.id, add({
      id: c.id, kind: "claim", form: c.part, text: c.text ?? null, people: [you], room, reasoning: c.reasoning ?? null, confidence: c.part === "guess" ? "low" : c.reasoning === "told" ? "high" : "medium",
      state: "current", lines: line("cites", ...from),
    }, Date.parse(c.asserted_at)));
  }
  for (let day = 3; day < WEEKS * 7 - 2; day += between(1, 5)) {
    const at = first + (Math.floor(day) + between(0.32, 0.96)) * DAY;
    add({ kind: "item", form: "message", text: null, by: you.id }, at);
    add({ kind: "item", form: "message", text: pick(["Noted. I'll come back to it on the day.", "Done.", "That one is on Thursday, not Friday.", "The quieter train is the 8:12.", "I'll keep that between us."]), by: nora.id }, at + 40_000);
  }
  for (const d of documents(now).payload!.items) {
    add({ kind: "item", form: "message", text: `I put it on one page: ${d.title}.`, by: nora.id, room: roomOf(d.room) }, Date.parse(d.created_at));
  }

  open(now, { add, line, mine });
  return rows.filter((r) => Date.parse(r.at) <= now.getTime()).map((r) => ({ ...r, lines: r.lines.slice(0, 32) }));
}

type Hand = { add: (row: New, at: number) => HoldingWhole; line: (type: HoldingLine["type"], ...to: (HoldingWhole | undefined)[]) => HoldingLine[]; mine: Map<string, HoldingWhole> };

/** More of what the open matters came from than their pages show: who said it how many hours ago, what was counted and read. */
const BEFORE: Record<string, { said: [Person, number, string][]; counted?: [number, string]; looked?: [number, string]; draws?: string }> = {
  "thread-dinner": {
    said: [[ravi, 216, "kiln street was so loud last time i lip-read the whole evening"], [theo, 52, "wednesday then? all of us and the cousins, so eight"], [ravi, 51, "eight. somebody book something"], [mei, 45, "i can do any time after six"]],
    counted: [49, "Noise came up in three of your last four dinners"], looked: [29.5, "Quiet places that seat eight"],
  },
  "thread-football": { said: [[mei, 48, "who's in goal this time"], [ravi, 47, "not me. fine, me"]], counted: [46, "Football has been short of players three times out of five"] },
  "thread-print": { said: [[theo, 69, "will there be the good tea"], [mei, 68, "bell is still broken, shout"]] },
  "thread-passport": { said: [], draws: "claim-kyoto" },
  "thread-boiler": { said: [[you, 53, "the boiler went off again in the night"], [theo, 52, "third time this month. calling someone"]], counted: [51, "The boiler has gone off three times this month"], looked: [30, "What a leaking pressure valve costs"] },
  "thread-taipei": { said: [[mei, 239, "no. i refuse"], [you, 238, "one last big walk before you go, promise"]] },
};

/** The matters that are open now, exactly as the page Threads has them, with what they came from. */
function open(now: Date, { add, line, mine }: Hand) {
  for (const th of sampleThreads(now)) {
    const room = roomOf(threadRoom[th.id]), own = { room, people: th.people };
    const more = BEFORE[th.id];
    const ago = (hours: number) => now.getTime() - hours * HOUR;
    const said = (more?.said ?? []).map(([by, h, text]) => add({ kind: "item", form: "message", text, by: by.id, room }, ago(h)));
    const told = th.rests_on.filter((r) => r.by).map((r) => add({ kind: "item", form: "message", text: room ? r.text!.replace(/^“|”$/g, "") : null, by: r.by!.id, room }, Date.parse(r.at!)));
    const read = more?.looked && add({ kind: "item", form: "page", text: more.looked[1], by: nora.id, room }, ago(more.looked[0]));
    // Nothing rests on what was only said after it.
    const words = [...said, ...told].sort((a, b) => a.at.localeCompare(b.at));
    const by = (at: number) => words.filter((w) => Date.parse(w.at) < at);
    const counted = more?.counted && add({ kind: "aggregate", form: "count", text: more.counted[1], ...own, lines: line("cites", ...by(ago(more.counted[0]))) }, ago(more.counted[0]));
    const beliefs = th.rests_on.filter((r) => !r.by).map((r) => {
      const guess = r.reasoning === "abduced";
      return add({
        kind: "claim", form: guess ? "guess" : "fact", text: r.text ?? null, ...own, reasoning: guess ? "abduced" : "told", confidence: guess ? "low" : "high", state: "current",
        lines: line("cites", (guess ? counted : read) || undefined, by(Date.parse(r.at!)).at(-1)),
      }, Date.parse(r.at!));
    });
    // Its page may show what it came to rest on later, after it was revised, so it stands after all of that.
    const from = [...beliefs, ...told, counted, read].flatMap((r) => (r ? [Date.parse(r.at)] : []));
    const since = Math.max(Date.parse(th.asserted_at ?? th.changed_at), ...from) + 60_000;
    const means = th.kind === "intention";
    const anchor = add({
      id: th.id, kind: means ? "intention" : "claim", form: means ? "achieve" : "situation", text: th.text ?? null, ...own,
      reasoning: means ? null : "told", confidence: means ? null : "high",
      state: !means ? "current" : th.state === "open" ? "open" : "ended", due_at: th.next_delivery_at ?? null, ended_at: th.ended_at ?? null, ending: th.ending as Holding["ending"] ?? null, thread: th.id,
      lines: means ? [...line("rests_on", ...beliefs, counted || undefined, ...told), ...line("draws_on", more?.draws ? mine.get(more.draws) : undefined)] : line("cites", ...by(since), counted || undefined, read || undefined),
    }, since);
    th.next.forEach((step, i) => add({
      id: `${th.id}-step-${i + 1}`, kind: "intention", form: "achieve", text: step.text ?? null, people: step.people, room, state: "open", due_at: step.next_delivery_at ?? null,
      lines: line("serves", anchor),
    }, since + (1 + i) * 60_000));
  }
}

/* It is told once, as of the first time it is asked for, and again only when something was done in it. */
let born: Date | null = null, told: Map<string, HoldingWhole> | null = null;
onAnnounce(() => { told = null; });
function everything(): Map<string, HoldingWhole> {
  born ??= clockNow();
  told ??= new Map(tell(born).sort((a, b) => b.at.localeCompare(a.at) || (a.id < b.id ? -1 : 1)).map((r) => [r.id, r]));
  return told;
}
const goesOn = (r: HoldingWhole) => r.state === "open" || (r.form === "situation" && (r.state === "current" || r.state === "disputed"));
const page = (rows: HoldingWhole[], next: string | null = null): Holdings => ({ items: rows.map(({ thread: _, unit: __, ...row }) => row), order: "newest", complete: true, next_cursor: next });

export function holdings({ unit, cursor, limit, ...asked }: HoldingsAsked): Holdings {
  const { since, until } = "since" in asked ? asked : {};
  const [from, to] = [since, until].map((iso) => iso && new Date(iso).toISOString());
  const rows = unit !== UNIT ? [] : [...everything().values()].filter((r) => (from ? r.at >= from && (!to || r.at < to) : goesOn(r)));
  const at = cursor ? rows.findIndex((r) => r.id === cursor) + 1 : 0;
  const items = rows.slice(at, at + Math.min(limit, PAGE));
  return page(items.map((r) => ({ ...r, text: null })), at + items.length < rows.length ? items.at(-1)!.id : null);
}
export const holdingWords = (unit: string, ids: string[]): Holdings => page(ids.slice(0, 50).flatMap((id) => (unit === UNIT && everything().get(id)) || []));
export const holding = (id: string): HoldingWhole | null => everything().get(id) ?? null;
