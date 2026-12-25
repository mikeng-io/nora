// The thread so far, on one length of it: what was said, what Nora noted, what was done and what is still to come, each a knot that leads to its place in the graph.
import { Link } from "@tanstack/react-router";
import { use, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import type { Schemas, ThreadDetail } from "../api/client";
import { shortly } from "../conversation/lines";
import { t, tn } from "../i18n";
import { useNow } from "../now";
import { hue, useNames } from "../shell/people";
import { calendarDay, clock, dayHeading } from "../time";
import { called, threadName } from "./called";
import { inTime, stepsOf } from "./data";
import { Lit } from "./Facts";
import { sentName } from "./sent";

type Knot = { key: string; /** Its row in the graph, where it has one. */ row: string | null; at: string; as: "said" | "noted" | "did" | "next"; by: Schemas["PersonRef"] | "nora" | null; text: string };
/** As many knots as a length of thread holds, and as few as make one. */
const MOST = 24, LEAST = 3;

/** Everything about a thread that has a time, the oldest first. */
export function courseOf(thread: ThreadDetail, now: number): Knot[] {
  const knots: (Omit<Knot, "at"> & { at: string | null })[] = [
    ...thread.rests_on.map((r) => {
      const hers = !!r.part || r.form === "intention";
      return { key: r.id, row: r.id, at: r.at, as: hers ? "noted" as const : "said" as const, by: hers || r.by_nora ? "nora" as const : r.by, text: (hers ? called(r) : r.form !== "media" && r.text ? shortly(r.text) : r.attached[0] && sentName(r.attached[0])) ?? "" };
    }),
    ...thread.parts.map((p) => ({ key: p.id, row: p.id, at: p.at, as: "noted" as const, by: "nora" as const, text: threadName(p) })),
    ...thread.happened.map((h, i) => ({ key: `did-${i}`, row: null, at: h.kind === "deed" ? h.at : h.ended_at, as: "did" as const, by: "nora" as const, text: called(h) ?? t("thread.aStepTaken") })),
    ...stepsOf(thread, now).map((s) => ({ key: `next-${s.id}`, row: null, at: s.at, as: "next" as const, by: "nora" as const, text: s.text ?? t("threads.nextStep") })),
  ];
  const seen = new Set<string>();
  return inTime(knots.filter((k): k is Knot => !!k.at && !!k.text && !seen.has(k.key) && !!seen.add(k.key)), (k) => k.at);
}

export function Course({ thread }: { thread: ThreadDetail }) {
  const now = useNow(), names = useNames(), { id: lit, light } = use(Lit), line = useRef<HTMLOListElement>(null);
  const all = useMemo(() => courseOf(thread, now), [thread, now]), knots = all.slice(-MOST);
  const [at, setAt] = useState<string | null>(null);
  // The newest is what one came for, and on a narrow page it would be out of sight.
  useEffect(() => { if (line.current) line.current.scrollLeft = line.current.scrollWidth; }, [knots.length]);
  if (knots.length < LEAST) return null;
  const said = knots.find((k) => k.key === (at ?? lit)) ?? knots.findLast((k) => k.as !== "next") ?? knots.at(-1)!;
  const point = (k: Knot | null) => { setAt(k?.key ?? null); light(k?.row ?? null); };
  const who = (k: Knot) => (k.by === "nora" ? "Nora" : k.by ? names([k.by]) : t("graph.somebody"));
  return (
    <section className="blk course">
      <h2>{t("thread.course")}{all.length > MOST && <span className="small soft">{tn("thread.courseOlder", all.length - MOST)}</span>}</h2>
      <ol ref={line} onPointerLeave={() => point(null)}>
        {knots.map((k, i) => {
          const day = calendarDay(Date.parse(k.at)), first = !i || calendarDay(Date.parse(knots[i - 1]!.at)) !== day;
          const about = { "aria-label": [who(k), clock(k.at), k.text].join(", "), onPointerEnter: () => point(k), onFocus: () => point(k), onBlur: () => point(null) };
          return (
            <li key={k.key} data-as={k.as} data-on={said.key === k.key || undefined} style={typeof k.by === "object" && k.by ? { "--h": hue(k.by.id) } as CSSProperties : undefined}>
              {first && <span className="small soft" aria-hidden="true">{dayHeading(Date.parse(k.at))}</span>}
              {k.row ? <Link to="/graph" search={{ row: k.row }} viewTransition {...about}><i /></Link> : <span tabIndex={0} role="img" {...about}><i /></span>}
            </li>
          );
        })}
      </ol>
      <p className="course-says" aria-hidden="true"><b>{who(said)}</b><span>{said.text}</span><time>{clock(said.at)}</time></p>
    </section>
  );
}
