import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, AudioLines, BrainCircuit, ChevronDown, FileText, Headphones, Image, KeyRound, MapPin, MessageCircle, Mic, Monitor, Moon, Wrench, type LucideIcon } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { Brand } from "../gate/Brand";
import { parts as joined, t } from "../i18n";
import { useNow } from "../now";
import { useManages } from "../shell/session";
import { Waiting } from "../shell/states";
import { still } from "../thread/pace";
import { Rosette } from "../thread/Rosette";
import { ReadNotice } from "../threads/ReadNotice";
import { dayLabel, hourMinute, lasted } from "../time";
import { begun, days, DAYS, fromBefore, type Day, type Interruption, type Past } from "./before";
import { useMends, type Mend } from "./mend";
import { s } from "./said";
import { howMany, word } from "./stands";
import { atPresent, faults, grouped, old, standOf, working, yet, type HealthPart, type PartState } from "./vitals";
import "./status.css";
import { meaning } from "./why";
import { known, nameOf, platformOf, saying, sentences, type Known } from "./words";

const ICONS = { voice: Mic, transcription: AudioLines, messages: MessageCircle, model: BrainCircuit, reflection: Moon, positions: MapPin, activity: Headphones, social: Image, files: FileText, computer: Monitor, sign_in: KeyRound } satisfies Record<Known, LucideIcon>;

/** Goes from the sentence to the row it speaks of: opens it, and its thread rings out. */
function goTo(from: Element, id: string) {
  const all = from.closest(".weft")!, row = all.querySelector<HTMLElement>(`[data-part="${CSS.escape(id)}"]`)!, days = row.querySelector("details");
  if (days) days.open = true;
  row.scrollIntoView({ block: "center", behavior: still() ? "auto" : "smooth" });
  row.querySelector<HTMLElement>("summary, .now-is")!.focus({ preventScroll: true });
  const nth = [...all.querySelectorAll("[data-part]")].indexOf(row);
  for (const thread of [all.querySelector(":scope > svg")!.children[nth], row.querySelector(".stub path")]) if (!still()) thread?.animate?.(RINGS, { duration: 1_100, delay: 420, easing: "linear" });
}
/** A thread that was plucked, coming to rest. */
const RINGS = [0, 5, -4.2, 3.4, -2.6, 1.8, -1, 0.5, 0].map((x) => ({ transform: `translate(${x}px, ${x / 2}px)` }));

/** Whether every part of Nora works: each one a thread that runs to her. Whoever may manage finds the days before as well. */
export function Status({ read }: { read: Schemas["health.list"] }) {
  const now = useNow(), { parts, mend } = useMends(atPresent(read, now)), [first, ...more] = saying(parts), worst = faults(parts)[0], alone = worst?.parts.length === 1 ? worst.parts[0]! : null, { count, all } = working(parts);
  // Whether somebody sees more than others is hers to say: only then the days before are answered. While none of them can be read, it stands that they look after something.
  const manages = useManages(), { fuller, sewn } = useQueries({
    queries: manages ? parts.map((p) => q.interruptions(p.id)) : [],
    combine: (all) => { const fuller = all.some((r) => r.data?.payload) || (all.some((r) => r.error) && !all.some((r) => r.data)); return { fuller, sewn: fuller || all.some((r) => r.isPending) }; },
  });
  const unasked = !parts.some((p) => p.id === "model");
  return (
    <>
      <div className="weft" style={{ "--all": parts.length } as CSSProperties}>
        <Weft parts={parts} />
        <header>
          <div>
            <h2>{worst ? <button type="button" onClick={(e) => goTo(e.currentTarget, worst.parts[0]!.id)}>{first}</button> : first}</h2>
            {alone && <p className="soft">{meaning(alone, !!mend(alone))}</p>}
            {alone && <Again mend={mend(alone)} />}
            {(count < all || unasked) && <p className="soft">{sentences([...more, count > 0 && count < all && howMany(parts, true), unasked && t("status.unasked")])}</p>}
          </div>
          <Rosette size={132} />
        </header>
        {sewn && <Key />}
        {grouped(parts).map(([group, all]) => (
          <section key={group}>
            <h3>{t(`status.group.${group}`)}</h3>
            <ul>{all.map((part) => (manages ? <Remembered key={part.id} part={part} now={now} mend={mend(part)} /> : <Part key={part.id} part={part} now={now} />))}</ul>
          </section>
        ))}
      </div>
      {fuller && <p className="small soft fuller">{t("status.fuller")}</p>}
    </>
  );
}

/** The mark of a part. */
export function PartMark({ id }: Pick<HealthPart, "id">) { const on = platformOf(id), Icon = known(id) ? ICONS[id] : Wrench; return on ? <Brand of={on} /> : <Icon className="i" aria-hidden="true" />; }
/** How a part is now, in words, and for how long where that is known. */
export function howLong(part: HealthPart, past: Past | null | undefined, now: number) { const since = begun(part, past), stand = standOf(part), is = word(stand); return since === null || yet(part) ? is : s(stand === "needs_you" ? "for.needs_you" : "for", { is, time: lasted(now - since) }); }
/** The way to where it is let in again, beside what says that somebody has to. */
const Again = ({ mend }: { mend: Mend | null }) => mend && <Link to={mend.to as never} className="mend" viewTransition>{mend.does}<ArrowRight className="i" aria-hidden="true" /></Link>;
/** What a part is now, and for how long where that is known. */
function Now({ part, past, now, mend }: { part: HealthPart; past?: Past | null | undefined; now: number; mend: Mend | null }) {
  const means = meaning(part, !!mend);
  return (
    <>
      <PartMark id={part.id} />
      <span className="says"><b>{nameOf(part)}</b>{means && <span className="small soft">{means}</span>}</span>
      <span className="how small">{howLong(part, past, now)}</span>
    </>
  );
}

const Part = ({ part, now, mend = null }: { part: HealthPart; now: number; mend?: Mend | null }) => <li data-part={part.id} data-state={part.state}><div className="now-is" tabIndex={-1}><Now part={part} now={now} mend={mend} /></div><Again mend={mend} /><Stub state={part.state} /></li>;

/** A part with its days before. Where Nora finds none to tell, it stands as it does for everybody. */
function Remembered({ part, now, mend }: { part: HealthPart; now: number; mend: Mend | null }) {
  const read = useQuery(q.interruptions(part.id)), past = read.data?.payload, { state } = part;
  // Its days are read less often than how it is, so once that is another they are read again.
  const was = useRef(state), { refetch } = read;
  useEffect(() => { if (was.current !== state) { was.current = state; void refetch(); } }, [state, refetch]);
  if (read.data && !past) return <Part part={part} now={now} mend={mend} />;
  return (
    <li data-part={part.id} data-state={part.state}>
      <details>
        <summary>
          <Now part={part} past={past} now={now} mend={mend} />
          <ChevronDown className="i turn" aria-hidden="true" />
          <Seam days={past ? days(part, past, now) : []} />
        </summary>
        <Told read={read} />
        {past && <><Scale /><Interrupted part={part} all={past} now={now} stale={old(past.covers.until, now)} /></>}
      </details>
      <Again mend={mend} />
      <Stub state={part.state} />
    </li>
  );
}

type Days = { data?: { payload: Past | null } | undefined; error: unknown; isPending: boolean; dataUpdatedAt: number };
const Told = ({ read }: { read: Days }) => <><ReadNotice error={read.error} what={t("read.past")} shownAt={read.data && read.dataUpdatedAt} />{read.isPending && <Waiting what={t("read.past")} many={1} />}</>;
const Scale = () => <p className="scale small soft" aria-hidden="true"><span>{t("status.daysAgo", { count: DAYS })}</span><span>{t("status.today")}</span></p>;
/** The days before of one part, by itself where the page has only its row. */
export const DaysBefore = ({ part, read, now }: { part: HealthPart; read: Days; now: number }) => {
  const past = read.data?.payload;
  return <div className="weft"><Told read={read} />{past && <><div><Seam days={days(part, past, now)} /><Scale /></div><Key /><Interrupted part={part} all={past} now={now} stale={old(past.covers.until, now)} /><p className="small soft">{t("status.fuller")}</p></>}</div>;
};

const STITCH: Record<Exclude<Day["state"], null> | "none", (x: number) => string> = {
  ok: (x) => `M${x + 1} 14L${x + 4} 6`,
  degraded: (x) => `M${x + 0.6} 10Q${x + 2.5} 19 ${x + 4.4} 10`,
  unavailable: (x) => `M${x + 0.6} 6L${x + 4.4} 14M${x + 4.4} 6L${x + 0.6} 14`,
  none: (x) => `M${x + 2.5} 10h.01`,
};
/** What each stitch of the seams says. */
const Key = () => (
  <p className="sewn small soft" aria-hidden="true">
    {(["ok", "degraded", "unavailable", "none"] as const).map((s) => <span key={s}><svg viewBox="-3 0 12 20"><path data-state={s} d={STITCH[s](0)} /></svg>{t(`status.key.${s}`)}</span>)}
  </p>
);

const STUB: Record<PartState, string> = { ok: "M2 11H36", degraded: "M2 9q5 9 11 3t11 1t12-1", unavailable: "M2 11h11q5 0 7-6M11 11q7 1 9 6M27 11h9", unknown: "M2 11H36" };
/** The end of its thread, for a page too narrow for the whole of it. */
const Stub = ({ state }: { state: PartState }) => <svg className="stub" viewBox="0 0 36 22" aria-hidden="true"><path data-state={state} d={STUB[state]} /></svg>;

/** The last days as stitches of a seam. The one under the pointer is named. */
function Seam({ days: all }: { days: Day[] }) {
  const [at, setAt] = useState<number | null>(null);
  const day = at === null ? undefined : all[at];
  return (
    <span
      className="seam" aria-hidden="true" onPointerLeave={() => setAt(null)}
      onPointerMove={(e) => { const box = e.currentTarget.getBoundingClientRect(); setAt(Math.max(0, Math.min(DAYS - 1, Math.floor(((e.clientX - box.left) / box.width) * DAYS)))); }}
    >
      <svg viewBox={`0 0 ${DAYS * 5} 20`} preserveAspectRatio="none">
        {(["none", "ok", "degraded", "unavailable"] as const).map((s) => <path key={s} data-state={s} d={all.map((d, i) => ((d.state ?? "none") === s ? STITCH[s](i * 5) : "")).join("")} />)}
      </svg>
      {day && <span className="small" style={{ "--at": `${((at! + 0.5) / DAYS) * 100}%` } as CSSProperties}>{joined([dayLabel(day.at), day.state ? word(standOf({ state: day.state, reason: null })) : t("status.notMeasured")])}</span>}
    </span>
  );
}

/** What is recorded of the days before. That nothing was interrupted is said only of a part that works, by an answer that is whole and new. */
function Interrupted({ part, all, now, stale }: { part: HealthPart; all: Past; now: number; stale: boolean }) {
  const quiet = !all.items.length && part.state === "ok" && !stale, measured = part.first_recorded_at && Date.parse(part.first_recorded_at), first = Date.parse(all.covers.since), cut = !!measured && measured < first;
  const span = (gap: Interruption) => {
    const { since, until } = gap, begins = Date.parse(since), ends = until ? Date.parse(until) : null, on = (ms: number) => joined([dayLabel(ms), hourMinute(ms)]);
    if (fromBefore(part, all, gap)) return ends === null ? t("status.sinceBefore", { from: dayLabel(begins) }) : t("status.spanBefore", { from: dayLabel(begins), until: on(ends) });
    return ends === null ? t("status.sinceThen", { from: on(begins) }) : t("status.span", { from: on(begins), until: dayLabel(ends) === dayLabel(begins) ? hourMinute(ends) : on(ends) });
  };
  return (
    <div className="gaps">
      {all.items.length > 0 && (
        <ol>
          {all.items.map((gap) => (
            <li key={gap.since} data-state={gap.state}>
              <b>{span(gap)}</b>
              <span className="small soft">{joined([word(standOf({ state: gap.state, reason: null })), (gap.until || !stale) && !fromBefore(part, all, gap) && lasted((gap.until ? Date.parse(gap.until) : now) - Date.parse(gap.since)), gap.reason && t(`status.why.${gap.reason}`)])}</span>
            </li>
          ))}
        </ol>
      )}
      <p className="small soft">{measured ? t(cut ? (quiet ? "status.nothingWithin" : "status.goesBack") : quiet ? "status.nothingSince" : "status.measuredFrom", { day: dayLabel(cut ? first : measured) }) : t("status.neverMeasured")}</p>
    </div>
  );
}

/** How far one reaches into its row, the size of the bend, and what the threads leave free. How far apart they run is the style's to say. */
const REACH = 26, BEND = 16, FREE = 50;
type Run = { y: number; state: PartState };
/** The threads themselves. They fall from her side by side and each turns into its row, the nearest first, so none crosses another. */
function Weft({ parts }: { parts: HealthPart[] }) {
  const svg = useRef<SVGSVGElement>(null);
  const [{ runs, wide, top }, set] = useState<{ runs: Run[]; wide: number; top: number }>({ runs: [], wide: 0, top: 0 });
  useLayoutEffect(() => {
    const el = svg.current!, all = el.parentElement!;
    const measure = () => {
      const box = all.getBoundingClientRect(), rows = [...all.querySelectorAll<HTMLElement>("[data-part]")], her = all.querySelector(".rosette")?.getBoundingClientRect();
      set({
        runs: rows.map((row) => { const b = row.querySelector("b")!.getBoundingClientRect(); return { y: b.top + b.height / 2 - box.top, state: row.dataset.state as PartState }; }),
        wide: el.clientWidth, top: her ? her.top + her.height / 2 - box.top : 0,
      });
    };
    measure();
    const seen = new ResizeObserver(measure);
    seen.observe(all);
    return () => seen.disconnect();
  }, [parts.map((p) => p.id + p.state).join()]);
  const middle = wide - 66, lanes = (wide - FREE) / Math.max(1, runs.length);
  return (
    <svg ref={svg} aria-hidden="true">
      {runs.map(({ y, state }, i) => {
        const lane = REACH + BEND + i * lanes, from = middle + (i - (runs.length - 1) / 2) * 2.4, down = top + 118;
        const falls = `M${from} ${top + 34}C${from} ${top + 84} ${lane} ${top + 70} ${lane} ${down}`, turns = `Q${lane} ${y} ${lane - BEND} ${y}H4`;
        if (state === "unavailable") {
          const end = y - 66, stub = lane - BEND - 10;
          return <g key={i} data-state={state}><path d={`${falls}V${end}c0 9 -1 15 -3 19M${lane} ${end - 2}q0 11 3 16M${lane - 0.6} ${end + 6}q0 8 -.5 15`} /><path d={`M4 ${y}H${stub}q8 0 11 -8M${stub - 4} ${y}q9 1 13 6M${stub} ${y}q6 0 12 -2`} /></g>;
        }
        // Slack hangs in waves, as far as its row is.
        const waves = Math.max(1, Math.round((y - BEND - down) / 44)), deep = (y - BEND - down) / waves;
        return <path key={i} data-state={state} d={state === "degraded" ? `${falls}${Array.from({ length: waves }, (_, k) => `q${k % 2 ? 7 : -7} ${deep / 2} 0 ${deep}`).join("")}${turns}` : `${falls}V${y - BEND}${turns}`} />;
      })}
    </svg>
  );
}
