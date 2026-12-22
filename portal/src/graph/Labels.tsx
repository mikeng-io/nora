import { useEffect, useMemo, useRef } from "react";
import { inLanguage, t } from "../i18n";
import { Avatar } from "../shell/people";
import { useMe } from "../shell/session";
import { clock } from "../time";
import emblem from "../../../assets/nora-emblem.svg";
import { dayAt } from "./eye";
import type { Held } from "./holdings";
import { DAY, dueOf, mattersOf, NORA, STRIP, type Graph, type Knot } from "./model";
import type { Scene } from "./scene";
import { firstOf, ticksOf } from "./ticks";
import { saidOf, wordsOf } from "./words";

const TICKS = 14, TAGS = 22;
/** How often it is worked out anew which rows speak, in ms, and for how many of them words are asked for at a time. */
const CHOOSES = 160, ASKS = 50;
/** The height of one flag with the air over it. */
const FLAG = 44;
const written = (as: Intl.DateTimeFormatOptions) => inLanguage((l) => new Intl.DateTimeFormat(l, as));
const month = written({ month: "long" }), date = written({ day: "numeric", month: "short" });
const weekday = written({ weekday: "short", day: "numeric" }), hour = written({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

const put = (el: HTMLElement, x: number, y: number) => { el.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`; };
const shown = (el: HTMLElement, on: boolean) => { if ((el.dataset.on === "") !== on) (on ? el.setAttribute("data-on", "") : el.removeAttribute("data-on")); };

/** The words in the picture: what is open, whose strip is whose, when it was, and close by what each row says. They are text on the page, moved with what they name. */
export function Labels({ held, open, onScene }: { held: Held; open: (k: Knot) => void; onScene: (place: ((s: Scene) => void) | null) => void }) {
  const root = useRef<HTMLDivElement>(null);
  const said = useRef<(Knot | null)[]>([]);
  const graph = held.graph.use(), me = useMe()?.person;
  const matters = useMemo(() => mattersOf(graph), [graph]);
  const placing = useMemo(() => placer(graph, held.say, root, said.current), [graph, held]);
  useEffect(() => (onScene(placing), () => onScene(null)), [placing, onScene]);
  useEffect(() => held.say(matters), [held, matters]);
  return (
    <div className="glabels" ref={root}>
      {graph.lanes.map((l) => {
        const who = l.by === me?.id ? me : l.by ? graph.people.get(l.by) : undefined;
        return (
          <span key={l.z} className="glane" data-lane={l.z}>
            {l.by === NORA ? <img className="nv" src={emblem} alt="" /> : who && <Avatar person={who} />}
            <span>{l.by === NORA ? "Nora" : who?.name ?? t("graph.elsewhere")}</span>
          </span>
        );
      })}
      {Array.from({ length: TICKS }, (_, i) => <span key={i} className="gtick" aria-hidden="true" />)}
      {Array.from({ length: TAGS }, (_, i) => <span key={i} className="gtag" aria-hidden="true" />)}
      {matters.filter((k) => k.read).map((k) => <Flag key={k.row.id} k={k} graph={graph} open={open} />)}
    </div>
  );
}

function Flag({ k, graph, open }: { k: Knot; graph: Graph; open: (k: Knot) => void }) {
  const due = dueOf(k, graph.present);
  return (
    <button className={due === null ? "gflag" : "gflag will"} data-flag={k.row.id} onClick={() => open(k)}>
      <b>{wordsOf(k)}</b>
      {due !== null && <span className="will-t">{t("room.nextAt", { time: clock(new Date(graph.zero + due * DAY).toISOString()) })}</span>}
      <i />
    </button>
  );
}

function placer(g: Graph, say: Held["say"], root: { current: HTMLDivElement | null }, said: (Knot | null)[]) {
  let last = 0, later = 0;
  const wide = new WeakMap<HTMLElement, number>();
  const widthOf = (el: HTMLElement) => { let w = wide.get(el); if (!w) wide.set(el, (w = el.offsetWidth)); return w; };
  const all = (name: string) => [...(root.current?.querySelectorAll<HTMLElement>(name) ?? [])];

  return (s: Scene) => {
    const { room, whole, eye } = s, [width, height] = s.size;
    const [left, right] = [room.left + 8, width - room.right - 8];
    const near = eye.day / whole.day, edge = s.moment;
    const quiet = s.wound > 0.12 || s.veil < 0.6;

    let over = Infinity;
    all(".glane").forEach((el) => {
      const z = Number(el.dataset.lane) + STRIP / 2;
      const day = Math.min(edge, dayAt(eye, right - 40, 0, z));
      const [x, y] = s.see(day, 0, z);
      put(el, x + 8, y - 11);
      const fits = width > 759 && x + widthOf(el) + 12 < right;
      el.toggleAttribute("data-bare", !fits);
      const on = !quiet && x > left && x < right - 24 && y < height - room.bottom && over - y > 14 && (fits || g.lanes[Number(el.dataset.lane)]!.by !== null);
      if (on) over = y;
      shown(el, on);
    });

    const step = eye.day > 520 ? 0.25 : eye.day > 84 ? 1 : eye.day > 40 && near > 1.2 ? 7 : 30;
    const ticks = all(".gtick");
    let from = left - 60;
    const days = ticksOf(firstOf(g.zero + Math.max(g.first, dayAt(eye, left, 0, 0)) * DAY, step), step, ticks.length, (d) => {
      const day = (d.getTime() - g.zero) / DAY, [x, y] = s.see(day, 0, -0.16);
      if (x > right - 30 || day > g.last + 3) return "end";
      if (!(x > left && x - from > 74 && y < height - room.bottom + 30)) return "none";
      from = x;
      return [x, y];
    });
    days.forEach(({ d, x, y }, i) => {
      const el = ticks[i]!, text = (step === 30 ? month : step === 7 ? date : step === 1 || !d.getHours() ? weekday : hour)().format(d);
      if (el.textContent !== text) el.textContent = text;
      put(el, x, y);
    });

    // The open matters stand in the free air over their knots, each on a line of its own that crosses no other; the soonest due come first where not all fit.
    const flags = all(".gflag").flatMap((el, due) => {
      const k = g.of(el.dataset.flag!);
      if (!k) return [];
      const [x, y] = s.see(k.t, k.y, k.z);
      return !quiet && k.t <= s.moment && s.now && x - widthOf(el) > left && x < right ? [{ el, k, due, x, y, level: 0 }] : [];
    });
    const sky = Math.min(height, ...flags.map((f) => f.y)) - 0.17 * eye.high;
    const most = Math.max(1, Math.floor((sky + 26 - room.top) / FLAG));
    const up: typeof flags = [];
    for (const f of flags) {
      const trial = [...up, f].sort((a, b) => a.x - b.x).reduce<number[]>((done, o, i, all_) => [...done, Math.max(0, ...all_.slice(0, i).map((e, j) => (e.x > o.x - widthOf(o.el) - 14 ? done[j]! + 1 : 0)))], []);
      if (Math.max(...trial) < most) (up.push(f), up.sort((a, b) => a.x - b.x), up.forEach((o, i) => { o.level = trial[i]!; }));
    }
    for (const el of all(".gflag")) shown(el, up.some((f) => f.el === el));
    const taken: { x: number; y: number; w: number; h: number }[] = [];
    for (const f of up) {
      const y = sky - (f.level + 1) * FLAG + 8;
      put(f.el, f.x - widthOf(f.el), y);
      f.el.style.setProperty("--down", `${Math.max(0, f.y - y - 8).toFixed(1)}px`);
      taken.push({ x: f.x - widthOf(f.el), y, w: widthOf(f.el), h: FLAG });
    }
    const free = (x: number, y: number, w: number, h: number) => !taken.some((o) => x < o.x + o.w + 10 && o.x < x + w + 10 && y < o.y + o.h + 4 && o.y < y + h);
    ticks.forEach((el, i) => { const d = days[i]; shown(el, !!d && !quiet && free(d.x, d.y, 60, 20)); });

    // Close by, rows speak for themselves, as many as have room.
    const tags = all(".gtag");
    if (near < 2.2 || quiet) { tags.forEach((el) => shown(el, false)); said.fill(null); return; }
    const now = performance.now();
    if (now - last < CHOOSES) later ||= window.setTimeout(() => { later = 0; s.ask(); }, CHOOSES);
    else {
      last = now;
      const found: { k: Knot; x: number; y: number; rank: number }[] = [], beside = (right - left) / 2, flagged = new Set(up.map((f) => f.k));
      for (const k of s.seen(left - beside, right + beside)) {
        const { kind, form } = k.row;
        if (flagged.has(k) || kind === "aggregate" || (kind === "item" && (form !== "message" || eye.day <= 300)) || (k.read && !k.row.text)) continue;
        const [x, y] = s.see(k.t, k.y, k.z);
        if (y < room.top || y > height - room.bottom || x < left - beside || x > right + beside) continue;
        found.push({ k, x, y, rank: (said.includes(k) ? -0.5 : 0) + (kind === "intention" ? (k.row.lines.some((l) => l.type === "serves") ? 2 : 0) : kind === "claim" ? 1 : 3) });
      }
      const chosen: Knot[] = [];
      for (const { k, x, y } of found.sort((a, b) => a.rank - b.rank)) {
        if (chosen.length >= tags.length) break;
        if (!k.read || x <= left || x >= right - 90) continue;
        const w = Math.min(190, wordsOf(k).length * 7);
        if (!free(x + 12, y - 18, w, 38)) continue;
        taken.push({ x: x + 12, y: y - 18, w, h: 38 });
        chosen.push(k);
      }
      // While there is room for more to speak, the words around the middle are read, and those just out of sight.
      if (chosen.length < tags.length) {
        const off = (o: { x: number }) => Math.abs(o.x - (left + right) / 2);
        say(found.filter((o) => !o.k.read).sort((a, b) => off(a) - off(b)).slice(0, ASKS).map((o) => o.k));
      }
      // One that stays keeps its place in the page, so it does not blink.
      const spare = tags.map((_, i) => i).filter((i) => !said[i] || !chosen.includes(said[i]!));
      for (const i of spare) said[i] = null;
      for (const k of chosen) if (!said.includes(k)) said[spare.shift()!] = k;
    }
    tags.forEach((el, i) => {
      const k = said[i];
      shown(el, !!k);
      if (!k) return;
      const text = saidOf(k);
      if (el.textContent !== text) (el.textContent = text, el.dataset.kind = k.row.kind);
      const [x, y] = s.see(k.t, k.y, k.z);
      put(el, x + 12, y - 9);
    });
  };
}
