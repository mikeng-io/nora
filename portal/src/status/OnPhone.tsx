import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, TriangleAlert } from "lucide-react";
import { lazy } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useNow } from "../now";
import { Line, Lines, Wants } from "../panel/Line";
import "../panel/lines.css";
import { useOver } from "../panel/over";
import { Late } from "../shell/Late";
import { useManages } from "../shell/session";
import { ReadNotice } from "../threads/ReadNotice";
import { useMends, type Mend } from "./mend";
import { As, howMany, MARKS } from "./stands";
import { howLong, PartMark } from "./Status";
import { atPresent, faults, grouped, standOf, type HealthPart } from "./vitals";
import { meaning } from "./why";
import { nameOf, saying } from "./words";

const Opened = lazy(() => import("./Opened"));

/** Health on a phone: first what does not work and why, and then the rest; without an answer, that she gives none. `barred`: whether the way around stands below the page and not over it, so that something can be told at the right edge. */
export default function OnPhone({ read, error, barred }: { read?: Schemas["health.list"] | undefined; error: unknown; barred: boolean }) {
  if (read) return <Parts read={read} barred={barred} />;
  return <><p className="cp-how" data-mood="bad" role="status"><TriangleAlert className="i" aria-hidden="true" />{t("status.silent")}</p><ReadNotice error={error} what={t("read.health")} /></>;
}
function Parts({ read, barred }: { read: Schemas["health.list"]; barred: boolean }) {
  const now = useNow(), { parts, mend } = useMends(atPresent(read, now)), opens = useManages(), off = faults(parts).flatMap((f) => f.parts), rest = grouped(parts).flatMap(([, all]) => all).filter((x) => !off.includes(x)), [mood, Mark] = MARKS[off[0] ? standOf(off[0]) : "works"];
  return (
    <>
      <p className="cp-how" data-mood={mood} role="status"><Mark className="i" aria-hidden="true" />{saying(parts)[0]}</p>
      {off.length > 0 && <Lines>{off.map((part) => <Part key={part.id} part={part} now={now} mend={mend(part)} opens={opens} off below />)}</Lines>}
      {rest.length > 0 && <Lines title={howMany(parts)}>{rest.map((part) => <Part key={part.id} part={part} now={now} mend={null} opens={opens} below={!barred} />)}</Lines>}
      {!parts.some((x) => x.id === "model") && <p className="small soft">{t("status.unasked")}</p>}
    </>
  );
}

/** One of them. For how long one was not well (`off`) is told by its days before, so of such a one they are read for its row already. `opens`: whether there is more to tell. `below`: whether how it is stands below its name. */
function Part({ part, now, mend, opens, off = false, below }: { part: HealthPart; now: number; mend: Mend | null; opens: boolean; off?: boolean; below: boolean }) {
  const sheet = useOver({ only: part.id }), past = useQuery({ ...q.interruptions(part.id), enabled: opens && off }).data?.payload, means = meaning(part, !!mend), how = <As stand={standOf(part)}>{howLong(part, past, now)}</As>;
  const again = mend && <Link to={mend.to as never} className="cp-go cp-mend">{mend.does}<ArrowRight className="i" aria-hidden="true" /></Link>;
  return (
    <li data-part={part.id}>
      <Line {...(opens && { onOpen: () => sheet.to(part.id) })} media={<PartMark id={part.id} />} name={nameOf(part)} {...(below ? { says: <Wants is={how}>{means}</Wants> } : { says: means, value: how })} />
      {again}
      {opens && <Late><Opened part={part} now={now} sheet={sheet} how={how} means={means} again={again} /></Late>}
    </li>
  );
}
