import { useEffect, useMemo, useRef } from "react";
import { inLanguage, t } from "../i18n";
import { Avatar } from "../shell/people";
import { clock } from "../time";
import emblem from "../../../assets/nora-emblem.svg";
import { dayAt } from "./eye";
import { firstOf, ticksOf } from "./ticks";
import { DAY, dueOf, NORA, STRIP, type Dated, type Graph, type Knot } from "./model";
import type { Scene } from "./scene";
import { quoted, wordsOf } from "./words";

const TICKS = 14, TAGS = 22;
/** The height of one flag with the air over it. */
const FLAG = 44;
const written = (as: Intl.DateTimeFormatOptions) => inLanguage((l) => new Intl.DateTimeFormat(l, as));
const month = written({ month: "long" }), date = written({ day: "numeric", month: "short" });
const weekday = written({ weekday: "short", day: "numeric" }), hour = written({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

const put = (el: HTMLElement, x: number, y: number) => { el.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`; };
const shown = (el: HTMLElement, on: boolean) => { if ((el.dataset.on === "") !== on) (on ? el.setAttribute("data-on", "") : el.removeAttribute("data-on")); };

/** The words in the picture: what is open, whose strip is whose, when it was, and close by what each row says. They are text on the page, moved with what they name. */
export function Labels({ graph, open, onScene }: { graph: Graph; open: (k: Knot) => void; onScene: (place: ((s: Scene) => void) | null) => void }) {
  const root = useRef<HTMLDivElement>(null);
  const said = useRef<(Dated | null)[]>([]);
  const placing = useMemo(() => placer(graph, root, said.current), [graph]);
  useEffect(() => (onScene(placing), () => onScene(null)), [placing, onScene]);
  return (
    <div className="glabels" ref={root}>
      {graph.lanes.map((l) => (
        <span key={l.z} className="glane" data-lane={l.z}>
          {l.by ? l.by.id === NORA ? <img className="nv" src={emblem} alt="" /> : <Avatar person={l.by} /> : null}
          <span>{l.by?.name ?? t("graph.elsewhere")}</span>
        </span>
      ))}
      {Array.from({ length: TICKS }, (_, i) => <span key={i} className="gtick" aria-hidden="true" />)}
      {Array.from({ length: TAGS }, (_, i) => <span key={i} className="gtag" aria-hidden="true" />)}
      {graph.open.map((k) => <Flag key={k.row.id} k={k} now={graph.now} open={open} />)}
    </div>
  );
}

function Flag({ k, now, open }: { k: Dated; now: number; open: (k: Knot) => void }) {
  const due = dueOf(k);
  return (
    <button className={due === null ? "gflag" : "gflag will"} data-flag={k.row.id} onClick={() => open(k)}>
      <b>{wordsOf(k.row)}</b>
      {due !== null && <span className="will-t">{t("room.nextAt", { time: clock(new Date(now + due * DAY).toISOString()) })}</span>}
      <i />
    </button>
  );
}

function placer(g: Graph, root: { current: HTMLDivElement | null }, said: (Dated | null)[]) {
  let last = 0;
  const wide = new WeakMap<HTMLElement, number>();
  const widthOf = (el: HTMLElement) => { let w = wide.get(el); if (!w) wide.set(el, (w = el.offsetWidth)); return w; };
  const all = (name: string) => [...(root.current?.querySelectorAll<HTMLElement>(name) ?? [])];
  const worth = g.knots.filter((k) => !g.open.includes(k) && (k.row.kind === "claim" || k.row.kind === "intention" || (k.row.kind === "item" && k.row.text && k.row.form === "message")));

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
    const days = ticksOf(firstOf(g.now + Math.max(g.first, dayAt(eye, left, 0, 0)) * DAY, step), step, ticks.length, (d) => {
      const day = (d.getTime() - g.now) / DAY, [x, y] = s.see(day, 0, -0.16);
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
      const k = g.open.find((o) => o.row.id === el.dataset.flag)!;
      const [x, y] = s.see(k.t, k.y, k.z);
      return !quiet && k.t <= s.moment && s.moment >= 0 && x - widthOf(el) > left && x < right ? [{ el, due, x, y, level: 0 }] : [];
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
    if (now - last > 160 || !s.flying) {
      last = now;
      const chosen: Dated[] = [];
      const words = eye.day > 300;
      const inView = worth.filter((k) => (words || k.row.kind !== "item") && k.t <= s.moment).map((k) => ({ k, at: s.see(k.t, k.y, k.z) })).filter(({ at: [x, y] }) => x > left && x < right - 90 && y > room.top && y < height - room.bottom);
      const rank = (k: Dated) => (said.includes(k) ? -0.5 : 0) + (k.row.kind === "intention" ? (k.before.some((l) => l.as === "serves") ? 2 : 0) : k.row.kind === "claim" ? 1 : 3);
      for (const { k, at: [x, y] } of inView.sort((a, b) => rank(a.k) - rank(b.k))) {
        if (chosen.length >= tags.length) break;
        const w = Math.min(190, wordsOf(k.row).length * 7);
        if (!free(x + 12, y - 18, w, 38)) continue;
        taken.push({ x: x + 12, y: y - 18, w, h: 38 });
        chosen.push(k);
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
      const text = quoted(k.row) ? t("graph.quote", { words: k.row.text! }) : wordsOf(k.row);
      if (el.textContent !== text) (el.textContent = text, el.dataset.kind = k.row.kind);
      const [x, y] = s.see(k.t, k.y, k.z);
      put(el, x + 12, y - 9);
    });
  };
}
