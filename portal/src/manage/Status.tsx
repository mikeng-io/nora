import { useQuery } from "@tanstack/react-query";
import { AudioLines, ChevronDown, FileText, Headphones, Image, KeyRound, MapPin, MessageCircle, Mic, Monitor, Moon, Wrench, type LucideIcon } from "lucide-react";
import { useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import type { HealthPart, Interruption, PartState, Read } from "../api/proposed";
import { q } from "../api/queries";
import { Brand } from "../gate/Brand";
import { parts as joined, t, tn } from "../i18n";
import { useNow } from "../now";
import { list, platformName } from "../shell/people";
import { Rosette } from "../thread/Rosette";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { age, dayLabel, hourMinute, lasted } from "../time";
import { atPresent, days, DAYS, faults, grouped, old, type Day, type Past } from "./vitals";

const KNOWN = { voice: Mic, transcription: AudioLines, model: MessageCircle, reflection: Moon, positions: MapPin, activity: Headphones, social: Image, files: FileText, computer: Monitor, sign_in: KeyRound } satisfies Record<string, LucideIcon>;
type Known = keyof typeof KNOWN;
const known = (id: string): id is Known => id in KNOWN;
/** The platform a part carries, if it is one. */
const platformOf = (id: string) => (id.startsWith("platform.") ? id.slice(9) : null);
const nameOf = ({ id }: HealthPart) => { const on = platformOf(id); return on ? platformName(on) : known(id) ? t(`status.part.${id}`) : id; };

/** What it means for people that a part is as it is. */
function meaning(part: HealthPart): string {
  const { id, state } = part, name = nameOf(part);
  if (state === "ok") return part.last_event_at ? t("status.lastActive", { age: age(part.last_event_at) }) : "";
  if (state === "unknown") return t("status.means.unknown");
  const says = platformOf(id) ? t(`status.means.platform.${state}`, { name }) : state === "degraded" ? t("status.means.slow") : t(known(id) ? `status.means.${id}` : "status.means.other");
  return sentences([says, part.reason && t(`status.reason.${part.reason}`)]);
}

const sentences = (all: (string | number | null | false | undefined)[]) => all.filter(Boolean).join(t("join.sentences"));
/** Several parts in one sentence. After the first, one that is no platform is no name and begins small. */
const named = (all: HealthPart[]) => list().format(all.map((p, i) => (i && !platformOf(p.id) ? nameOf(p).replace(/^\p{Lu}(?=\p{Ll})/u, (c) => c.toLowerCase()) : nameOf(p))));
/** What is wrong, one sentence for each kind of trouble, the worst first; or that nothing is. */
function saying(parts: HealthPart[]): [first: string, ...string[]] {
  const [first, ...more] = faults(parts).map((f) => (f.parts.length === parts.length && parts.length > 1 ? t(`status.head.all.${f.state}`) : tn(`status.head.${f.state}`, f.parts.length, { names: named(f.parts) })));
  return first === undefined ? [t("status.head.ok")] : [first, ...more];
}

/** The same in one mark, for whoever is not on this page. Where there is no part, nothing was checked and there is nothing to say. */
export function Lamp({ read }: { read: Read<HealthPart[]> }) {
  const parts = atPresent(read, useNow());
  if (!parts.length) return null;
  return <i className="lamp" data-state={faults(parts)[0]?.state} role="img" aria-label={saying(parts)[0]} />;
}

/** Whether every part of Nora works: each one a thread that runs to her. */
export function Status({ read }: { read: Read<HealthPart[]> }) {
  const now = useNow(), parts = atPresent(read, now), [first, ...more] = saying(parts), well = parts.filter((p) => p.state === "ok").length;
  return (
    <div className="weft" style={{ "--all": parts.length } as CSSProperties}>
      <Weft parts={parts} />
      <header>
        <div>
          <h2>{first}</h2>
          {well < parts.length && <p className="soft">{sentences([...more, well && tn("status.rest", well)])}</p>}
        </div>
        <Rosette size={132} />
      </header>
      {grouped(parts).map(([group, all]) => (
        <section key={group}>
          <h3>{t(`status.group.${group}`)}</h3>
          <ul>{all.map((part) => <Part key={part.id} part={part} now={now} />)}</ul>
        </section>
      ))}
    </div>
  );
}

function Part({ part, now }: { part: HealthPart; now: number }) {
  const read = useQuery(q.interruptions(part.id)), on = platformOf(part.id), Icon = known(part.id) ? KNOWN[part.id] : Wrench;
  const past = read.data?.payload ?? { items: [], complete: false };
  return (
    <li data-part={part.id} data-state={part.state}>
      <details>
        <summary>
          {on ? <Brand of={on} /> : <Icon className="i" aria-hidden="true" />}
          <span className="says"><b>{nameOf(part)}</b><span className="small soft">{meaning(part)}</span></span>
          <span className="how small">{part.since && part.state !== "ok" ? t("status.for", { state: t(`status.is.${part.state}`), time: lasted(now - Date.parse(part.since)) }) : t(`status.is.${part.state}`)}</span>
          <ChevronDown className="i turn" aria-hidden="true" />
          <Seam days={read.data ? days(part, past, now, Date.parse(read.data.when)) : []} />
        </summary>
        <ReadNotice error={read.error} what={t("read.past")} shownAt={read.data && read.dataUpdatedAt} />
        {read.isPending && <Waiting what={t("read.past")} many={1} />}
        {read.data && !read.data.payload && <p className="small soft">{t("read.nothing")}</p>}
        {read.data?.payload && <Interrupted part={part} all={past} now={now} stale={old(read.data.when, now)} />}
      </details>
    </li>
  );
}

const STITCH: Record<Exclude<Day["state"], null> | "none", (x: number) => string> = {
  ok: (x) => `M${x + 1} 14L${x + 4} 6`,
  degraded: (x) => `M${x + 0.6} 10Q${x + 2.5} 19 ${x + 4.4} 10`,
  unavailable: (x) => `M${x + 0.6} 6L${x + 4.4} 14M${x + 4.4} 6L${x + 0.6} 14`,
  none: (x) => `M${x + 2.5} 10h.01`,
};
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
      {day && <span className="small" style={{ "--at": `${((at! + 0.5) / DAYS) * 100}%` } as CSSProperties}>{joined([dayLabel(day.at), day.state ? t(`status.is.${day.state}`) : t("status.notMeasured")])}</span>}
    </span>
  );
}

/** What is recorded of the days before. That nothing was interrupted is said only of a part that works, by an answer that is whole and new. */
function Interrupted({ part, all, now, stale }: { part: HealthPart; all: Past; now: number; stale: boolean }) {
  const quiet = all.complete && !all.items.length && part.state === "ok" && !stale;
  const span = ({ from: a, until }: Interruption) => {
    const begins = Date.parse(a), ends = until ? Date.parse(until) : null, on = (ms: number) => joined([dayLabel(ms), hourMinute(ms)]);
    return ends === null ? t("status.sinceThen", { from: on(begins) }) : t("status.span", { from: on(begins), until: dayLabel(ends) === dayLabel(begins) ? hourMinute(ends) : on(ends) });
  };
  return (
    <div className="gaps">
      {all.items.length > 0 && (
        <ol>
          {all.items.map((gap) => (
            <li key={gap.from} data-state={gap.state}>
              <b>{span(gap)}</b>
              <span className="small soft">{joined([t(`status.is.${gap.state}`), (gap.until || !stale) && lasted((gap.until ? Date.parse(gap.until) : now) - Date.parse(gap.from)), gap.reason && t(`status.why.${gap.reason}`)])}</span>
            </li>
          ))}
        </ol>
      )}
      {!all.complete && <p className="small soft">{t("read.partly")}</p>}
      <p className="small soft">{part.recorded_since ? t(quiet ? "status.nothingSince" : "status.measuredFrom", { day: dayLabel(Date.parse(part.recorded_since)) }) : t("status.neverMeasured")}</p>
    </div>
  );
}

/** How far apart the threads run, how far one reaches into its row, and the size of the bend. */
const LANE = 7, REACH = 26, BEND = 16;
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
  const middle = wide - 66;
  return (
    <svg ref={svg} aria-hidden="true">
      {runs.map(({ y, state }, i) => {
        const lane = REACH + BEND + i * LANE, from = middle + (i - (runs.length - 1) / 2) * 2.4, down = top + 118;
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
