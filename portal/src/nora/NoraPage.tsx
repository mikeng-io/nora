import { useQuery } from "@tanstack/react-query";
import { BellRing, FileText, Globe, MapPinned, MessageCircle, Send, Wrench } from "lucide-react";
import type { CSSProperties } from "react";
import type { Lesson, Skill, Tool } from "../api/proposed";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t, tn } from "../i18n";
import { useMe } from "../shell/session";
import { Rosette } from "../thread/Rosette";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Waiting } from "../shell/states";
import { age, clock } from "../time";
import { Knots } from "./Knots";

/** Nora as a reader may know her: what she is doing, her doctrine, her tools, skills and lessons. */
export function NoraPage() {
  const state = useQuery(q.nora);
  const doctrine = useQuery(q.doctrine);
  const tools = useQuery(q.tools);
  const skills = useQuery(q.skills);
  const lessons = useQuery(q.lessons);
  const me = useMe();
  const s = state.data?.payload;
  return (
    <div className="in wide about-her">
      <div className="hail">
        <Rosette size={260} />
        <div>
          <h1>Nora</h1>
          <p className="swap" key={s?.state ?? "none"}>{s ? t(`nora.state.${s.state}`) : !state.isPending && t("nora.state.unknown")}</p>
          {s?.next_step && s.next_step_at && <p className="soft"><span className="will-t">{clock(s.next_step_at)}</span> {s.next_step}</p>}
          {state.isPending && <Waiting what={t("read.nora")} like="words" many={2} />}
          <button className="b pri" onClick={() => askAbout(null)}>
            <MessageCircle className="i" aria-hidden="true" />
            {t("nora.talk")}
          </button>
        </div>
      </div>
      <ReadNotice error={state.error} what={t("read.nora")} />

      <section>
        <h2 className="sr">{t("nora.doctrine")}</h2>
        <Held read={doctrine} what={t("read.doctrine")} like="words" many={6}>{({ sections }) => <div className="creed">{sections.map((d) => <Creed key={d.title} title={d.title} text={d.text} />)}</div>}</Held>
      </section>

      <section className="blk rise">
        <h2>{t("nora.tools")}</h2>
        <Held read={tools} what={t("read.tools")}>{(all) => <ul className="hung">{all.map((tool, i) => <Hung key={tool.name} tool={tool} at={i} />)}</ul>}</Held>
      </section>

      <section className="blk rise">
        <h2>{t("nora.skills")}</h2>
        <p className="soft">{t("nora.skillsNote")}</p>
        <Held read={skills} what={t("read.skills")}>{(all) => {
          const some = (kind: Skill["kind"]) => all.filter((k) => k.kind === kind);
          return (
            <>
              <h3 className="sec">{t("nora.skills.learned")}</h3>
              {some("learned").length === 0 && <p className="soft">{t("nora.noLearned")}</p>}
              <ul className="cardsof">{some("learned").map((k) => <Learned key={k.name} skill={k} />)}</ul>
              <h3 className="sec">{t("nora.skills.authored")}</h3>
              <ul className="cardsof">{some("authored").map((k) => <li key={k.name} className="sprig plain"><b>{k.name}</b><p className="small soft">{k.when}</p></li>)}</ul>
            </>
          );
        }}</Held>
      </section>

      {me?.operator && (
        <section className="blk rise">
          <h2>{t("nora.lessons")} <span className="tag" style={{ verticalAlign: "middle" }}>{t("nora.operatorOnly")}</span></h2>
          <p className="soft">{t("nora.lessonsNote")}</p>
          <Held read={lessons} what={t("read.lessons")}>{(all) => <ul className="cardsof">{all.map((l) => <Learnt key={l.text} lesson={l} />)}</ul>}</Held>
        </section>
      )}
    </div>
  );
}

/** One part of her doctrine. Its first sentence is the part, so it is the one that is large. */
function Creed({ title, text }: { title: string; text: string }) {
  const end = text.search(/[.!?。！？](\s|$)/) + 1 || text.length;
  return (
    <div className="rise">
      <h3>{title}</h3>
      <p>{text.slice(0, end)}</p>
      {text.slice(end).trim() && <p className="soft">{text.slice(end).trim()}</p>}
    </div>
  );
}

const ICONS: [RegExp, typeof Globe][] = [[/web|search/i, Globe], [/place|route|map/i, MapPinned], [/document|file/i, FileText], [/remind|later|schedul/i, BellRing], [/send|message/i, Send]];

/** A tool, hung on her thread. Touched, it swings. */
function Hung({ tool, at }: { tool: Tool; at: number }) {
  const Icon = ICONS.find(([named]) => named.test(tool.name))?.[1] ?? Wrench;
  return (
    <li style={{ "--at": at } as CSSProperties}>
      <span className="bob"><Icon className="i" aria-hidden="true" /></span>
      <b>{tool.name}</b>
      <p className="small soft">{tool.description}</p>
    </li>
  );
}

function Learned({ skill }: { skill: Skill }) {
  return (
    <li className="sprig">
      <Knots count={skill.rests_on} how={skill.standing ?? "new"} />
      <b>{skill.name}</b>
      <p className="small soft">{skill.when}</p>
      <p className="small soft base">
        {skill.standing && <span className="tag">{t(`nora.standing.${skill.standing}`)}</span>}
        {skill.learned_at && tn("nora.learnedFrom", skill.rests_on, { age: age(skill.learned_at) })}
      </p>
    </li>
  );
}

function Learnt({ lesson }: { lesson: Lesson }) {
  return (
    <li className="sprig">
      <Knots count={lesson.times_borne_out} how="holding" />
      <p className="saying">{lesson.text}</p>
      <p className="small soft base">{tn("nora.lessonFrom", lesson.times_borne_out, { from: lesson.from, age: age(lesson.learned_at) })}</p>
    </li>
  );
}
