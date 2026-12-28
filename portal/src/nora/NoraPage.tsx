import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, ChevronDown, CircleUser, MessageCircle } from "lucide-react";
import { useMemo, useState } from "react";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t, tn } from "../i18n";
import { useNow } from "../now";
import { Reaching } from "../shell/icons";
import { Nothing, Waiting } from "../shell/states";
import { atPresent, faults, hers } from "../status/vitals";
import { saying } from "../status/words";
import { useHer } from "../thread/her";
import { Rosette } from "../thread/Rosette";
import { stepsAhead, unitsOf, useThreads } from "../threads/data";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { abilities } from "./abilities";
import { Cord } from "./Cord";

/** The page about Nora: how she is, what she can do, what she learned with the people here, and the ways on. */
export function NoraPage() {
  const tools = useQuery(q.tools), unserved = tools.error instanceof Unserved;
  return (
    <div className="in wide about-her">
      <div className="corded">
        <Cord />
        <Hail />
        {!unserved && (
          <>
            <section className="blk">
              <h2 data-on="past">{t("nora.can")}</h2>
              <div data-on="hung"><Held read={tools} what={t("nora.can")} none={t(tools.data?.payload === null ? "nora.toolsUnread" : "nora.noTools")} like="rows" many={5}>{({ items }) => <Abilities tools={items} />}</Held></div>
            </section>
            <Learned />
            <Written />
          </>
        )}
        <nav className="onward" aria-label={t("nora.onward")}>
          <Link to="/you" viewTransition><span className="tile" data-on="end"><CircleUser className="i" aria-hidden="true" /></span><span><b>{t("nora.toYou")}</b><span className="small soft">{t("nora.toYou.line")}</span></span><ArrowRight className="i" aria-hidden="true" /></Link>
          <Link to="/status" viewTransition><span className="tile" data-on="end"><Reaching /></span><span><b>{t("nora.toStatus")}</b><span className="small soft">{t("nora.toStatus.line")}</span></span><ArrowRight className="i" aria-hidden="true" /></Link>
        </nav>
        {unserved && <ReadNotice error={tools.error} what={t("read.her")} />}
      </div>
    </div>
  );
}

/** Herself: how she is and why, what she does next for the one who looks, and a way to talk with her. */
function Hail() {
  const { state } = useHer(), now = useNow(), health = useQuery({ ...q.health, retryOnMount: false }).data, { items, all } = useThreads();
  // While she is seen at work, that nobody can tell of a part is no news.
  const why = health && state !== "silent" && faults(hers(atPresent(health, now))).find((f) => state !== "awake" || f.state === "degraded")?.parts[0];
  const next = all ? stepsAhead(items, now)[0] : undefined;
  return (
    <div className="hail" data-on="hail">
      <span data-on="clasp"><Rosette size={260} /></span>
      <div>
        <h1>Nora</h1>
        {state ? <p className="swap" key={state}>{t(`nora.state.${state}`)}</p> : <Waiting what={t("read.nora")} like="words" many={1} />}
        {why && <Link className="soft" to="/status" viewTransition>{saying([why])[0]}</Link>}
        {next && (
          <Link to="/threads/$id" params={{ id: next.thread.id }} viewTransition>
            <span className="will-t">{t("room.nextAt", { time: clock(new Date(next.ms).toISOString()) })}</span> {next.text ?? t("threads.nextStep")}
          </Link>
        )}
        <button className="b pri" onClick={() => askAbout(null)}>
          <MessageCircle className="i" aria-hidden="true" />
          {t("nora.talk")}
        </button>
      </div>
    </div>
  );
}

/** What she can do, hung on her thread. Touched, it swings; opened, it says all that it is made of, in the words Nora serves, which are English. */
function Abilities({ tools }: { tools: Schemas["SystemTool"][] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <ul className="hung">
      {abilities(tools).map(({ id, Icon, told, tools: made }) => (
        <li key={id}>
          <button type="button" data-on="hook" aria-expanded={open === id} aria-controls={`can-${id}`} onClick={() => setOpen(open === id ? null : id)}>
            <span className="bob"><Icon className="i" /></span>
            <b>{t(`nora.can.${id}`)}<ChevronDown className="i turn" aria-hidden="true" /></b>
            {told && <span className="small soft">{t(`nora.can.${id}.line`)}</span>}
          </button>
          <div className="why" id={`can-${id}`} data-open={open === id} inert={open !== id}>
            <div><ul className="within" lang="en">{made.map((tool) => <li key={tool.id}>{tool.description ?? tool.title}</li>)}</ul></div>
          </div>
        </li>
      ))}
    </ul>
  );
}

/** What she learned with the people here, for each group of rooms apart, for she uses it nowhere else. */
function Learned() {
  const rooms = useQuery(q.rooms), units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const reads = useQueries({ queries: units.map((u) => q.skills(u.id)) });
  const error = rooms.error ?? reads.find((r) => r.error)?.error ?? null, waits = !error && (rooms.isPending || reads.some((r) => r.isPending)), lacks = [rooms, ...reads].some((r) => r.data?.payload?.complete === false);
  const told = units.map((u, i) => ({ ...u, skills: reads[i]!.data?.payload?.items.filter((k) => k.kind === "learned") ?? [] })).filter((u) => u.skills.length);
  return (
    <section className="blk" data-on="past">
      <h2>{t("nora.learned")}</h2>
      {told.length > 0 && <p className="soft">{t("nora.learnedNote")}</p>}
      <ReadNotice error={error} what={t("nora.learned")} shownAt={reads.find((r) => r.error && r.data)?.dataUpdatedAt} />
      {waits && <Waiting what={t("nora.learned")} />}
      {told.map((u) => (
        <div key={u.id}>
          {units.length > 1 && <h3 className="sec">{u.name}</h3>}
          <ul className="knotted">{u.skills.map((k) => <Knotted key={k.id} skill={k} />)}</ul>
        </div>
      ))}
      {!told.length && !waits && !error && !lacks && <Nothing>{t("nora.noLearned")}</Nothing>}
      {lacks && <p className="small soft">{t("read.partly")}</p>}
    </section>
  );
}

/** One skill of her own. When she uses it is what people know it by; its title is a few words that she gave it. */
function Knotted({ skill: { when, title, state, rests_on, learned_at } }: { skill: Schemas["SystemSkill"] }) {
  return (
    <li>
      <span className="knots" data-state={state} aria-hidden="true">{Array.from({ length: Math.min(rests_on ?? 1, 8) }, (_, i) => <i key={i} />)}</span>
      <div className="rise">
        <p>{when ?? title}</p>
        {when && <span className="small">{title}</span>}
        <span className="small soft">
          {state && <span className="tag">{t(`nora.skill.${state}`)}</span>}
          {rests_on !== null && learned_at && tn("nora.restsOn", rests_on, { age: age(learned_at) })}
        </span>
      </div>
    </li>
  );
}

/** Those that come with Nora have words here in each language. One from a plugin goes by the words it is served with. */
const OWN = ["computer-use", "document-creation", "image-generation", "navigation", "video-generation"] as const;
const own = (id: string): id is (typeof OWN)[number] => (OWN as readonly string[]).includes(id);

/** The skills that were written for her, the same for everyone. */
function Written() {
  const read = useQuery(q.skills());
  if (read.data && !read.data.payload?.items.length && read.data.payload?.complete !== false) return null;
  return (
    <section className="blk" data-on="past">
      <h2>{t("nora.written")}</h2>
      <Held read={read} what={t("nora.written")}>{({ items }) => (
        <ul className="written">
          {items.filter((k) => k.kind === "authored").map(({ id, title, when }) => (own(id)
            ? <li key={id}><b>{t(`nora.skill.${id}`)}</b><span className="small soft">{t(`nora.skill.${id}.when`)}</span></li>
            : <li key={id} lang="en"><b>{title}</b>{when && <span className="small soft">{when}</span>}</li>))}
        </ul>
      )}</Held>
    </section>
  );
}
