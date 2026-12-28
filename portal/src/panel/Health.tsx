import { useQuery } from "@tanstack/react-query";
import { Check, CircleDashed, CircleQuestionMark, Timer, TriangleAlert, X, type LucideIcon } from "lucide-react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useNow } from "../now";
import { DaysBefore, howLong, PartMark } from "../status/Status";
import { atPresent, faults, grouped, silent, yet, type HealthPart, type PartState } from "../status/vitals";
import { meaning, nameOf, saying } from "../status/words";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Below } from "./Below";
import { Line, Lines, Wants } from "./Line";
import { useOver } from "./over";
import { Head, Is, type Mood } from "./parts";
import { p } from "./words";

const MOODS: Record<PartState, [Mood, LucideIcon]> = { ok: ["ok", Check], degraded: ["soft", Timer], unavailable: ["bad", X], unknown: ["soft", CircleQuestionMark] };

/** Health on a phone (docs/design/web/status.md has it for everybody): first what does not work and why, and then the rest. The days before of each open from below, and are read then. */
export function Health() {
  const read = useQuery(q.health), now = useNow(), parts = read.data ? atPresent(read.data, now) : [], off = faults(parts).flatMap((f) => f.parts), rest = grouped(parts).flatMap(([, all]) => all).filter((x) => !off.includes(x)), worst = off[0], [mood, Mark] = MOODS[worst?.state ?? "ok"];
  return (
    <>
      <Head title={p("page.health")} lede={t("status.lede")} />
      {silent(read.error) && !read.data
        ? <><p className="cp-how" data-mood="bad" role="status"><TriangleAlert className="i" aria-hidden="true" />{t("status.silent")}</p><ReadNotice error={read.error} what={t("read.health")} /></>
        : <Held read={read} what={t("read.health")} many={6} none={t("status.nothing")}>{() => (
          <>
            <p className="cp-how" data-mood={mood} role="status"><Mark className="i" aria-hidden="true" />{saying(parts)[0]}</p>
            {off.length > 0 && <Lines>{off.map((part) => <Part key={part.id} part={part} now={now} off />)}</Lines>}
            {rest.length > 0 && <Lines title={p("bar.work", { count: parts.filter((x) => x.state === "ok").length, all: parts.length })}>{rest.map((part) => <Part key={part.id} part={part} now={now} />)}</Lines>}
            {!parts.some((x) => x.id === "model") && <p className="small soft">{t("status.unasked")}</p>}
          </>
        )}</Held>}
    </>
  );
}

/** One of them. For how long one was not well is told by its days before, so of such a one they are read for its row already. */
function Part({ part, now, off = false }: { part: HealthPart; now: number; off?: boolean }) {
  const [over, to] = useOver(), open = over === part.id, read = useQuery({ ...q.interruptions(part.id), enabled: off || open }), [mood, mark] = MOODS[part.state], means = meaning(part), how = <Is mood={mood} mark={yet(part) ? CircleDashed : mark}>{howLong(part, read.data?.payload, now)}</Is>;
  return (
    <li data-part={part.id}>
      <Line onOpen={() => to(part.id)} media={<PartMark id={part.id} />} name={nameOf(part)} {...(off ? { says: <Wants is={how}>{means}</Wants> } : { says: means, value: how })} />
      <Below title={nameOf(part)} open={open} onOpen={(is) => to(is ? part.id : null)}>
        <p>{how}</p>
        {means && <p>{means}</p>}
        <DaysBefore part={part} read={read} now={now} />
      </Below>
    </li>
  );
}
