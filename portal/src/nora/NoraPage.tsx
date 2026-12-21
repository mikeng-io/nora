import { useQuery } from "@tanstack/react-query";
import { MessageCircle } from "lucide-react";
import type { CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import type { Skill } from "../api/proposed";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t, tn } from "../i18n";
import { ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";

/** Nora as a reader may know her: what she is doing, her doctrine, her tools, skills and lessons. */
export function NoraPage() {
  const state = useQuery(q.nora);
  const doctrine = useQuery(q.doctrine);
  const tools = useQuery(q.tools);
  const skills = useQuery(q.skills);
  const lessons = useQuery(q.lessons);
  const me = useQuery(q.me).data?.payload;
  const s = state.data?.payload;
  const authored = skills.data?.payload?.filter((k) => k.kind === "authored") ?? [];
  const learned = skills.data?.payload?.filter((k) => k.kind === "learned") ?? [];
  return (
    <div className="in wide">
      <div className="top" style={{ alignItems: "center" }}>
        <img className="nv on" src={emblem} alt="" style={{ width: 56, height: 56, padding: 8 }} />
        <div>
          <h1>Nora</h1>
          <p className="soft swap" key={s?.state ?? "none"}>
            {s ? t(`nora.state.${s.state}`) : t("nora.state.unknown")}
            {s?.next_step && s.next_step_at ? ` · ${t("nora.nextStep", { time: clock(s.next_step_at), step: s.next_step })}` : ""}
          </p>
        </div>
        <button className="b" onClick={() => askAbout(null)}>
          <MessageCircle className="i" aria-hidden="true" />
          {t("nora.talk")}
        </button>
      </div>
      <ReadNotice error={state.error} what={t("read.nora")} />

      <div className="cols" style={{ "--side": "304px" } as CSSProperties}>
        <div>
          <section className="blk">
            <h2>{t("nora.doctrine")}</h2>
            <p className="small soft">{t("nora.doctrineNote")}</p>
            <ul className="list">
              {doctrine.data?.payload?.sections.map((d) => (
                <li key={d.title} style={{ padding: "12px 0" }}>
                  <b style={{ fontWeight: 600 }}>{d.title}</b>
                  <p style={{ marginTop: 4 }}>{d.text}</p>
                </li>
              ))}
            </ul>
          </section>
          <section className="blk">
            <h2>{t("nora.skills")}</h2>
            <p className="small soft">{t("nora.skillsNote")}</p>
            <h3 className="sec">{t("nora.skillsAuthored")}</h3>
            <ul className="list">{authored.map((k) => <SkillRow key={k.name} skill={k} />)}</ul>
            <h3 className="sec">{t("nora.skillsLearned")}</h3>
            {skills.data && learned.length === 0 && <p className="soft">{t("nora.noLearned")}</p>}
            <ul className="list">{learned.map((k) => <SkillRow key={k.name} skill={k} />)}</ul>
          </section>
        </div>
        <div className="side">
          <section className="blk">
            <h2>{t("nora.tools")}</h2>
            <ul className="list">
              {tools.data?.payload?.map((tool) => (
                <li key={tool.name}>
                  <div className="li"><div><b>{tool.name}</b><div className="small soft">{tool.description}</div></div></div>
                </li>
              ))}
            </ul>
          </section>
          {me?.operator && (
            <section className="blk">
              <h2>{t("nora.lessons")} <span className="tag" style={{ verticalAlign: "middle" }}>{t("nora.operatorOnly")}</span></h2>
              <p className="small soft">{t("nora.lessonsNote")}</p>
              <ul className="list">
                {lessons.data?.payload?.map((l) => (
                  <li key={l.text} style={{ padding: "12px 0" }}>
                    <div>{l.text}</div>
                    <div className="small soft">{tn("nora.lessonFrom", l.times_borne_out, { from: l.from, age: age(l.learned_at) })}</div>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      </div>
    </div>
  );
}

function SkillRow({ skill }: { skill: Skill }) {
  return (
    <li>
      <div className="li">
        <div>
          <b>{skill.name}</b>
          <div className="small soft">
            {skill.when}
            {skill.kind === "learned" && skill.learned_at
              ? ` · ${tn("nora.learnedFrom", skill.rests_on, { age: age(skill.learned_at) })}`
              : ""}
          </div>
        </div>
        {skill.standing && <span className="tag">{t(`nora.standing.${skill.standing}`)}</span>}
      </div>
    </li>
  );
}
