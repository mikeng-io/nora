import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Check, CircleAlert, Plus } from "lucide-react";
import { useState, type CSSProperties } from "react";
import { proposed } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { Avatar, platformName } from "../shell/people";
import { ReadNotice } from "../threads/ReadNotice";
import { age } from "../time";

/** For those allowed a management act: people, rooms and access within their reach, and Nora's health. */
export function ManagePage() {
  const identities = useQuery(q.identities);
  const grants = useQuery(q.grants);
  const rooms = useQuery(q.rooms);
  const health = useQuery(q.health);
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("manage.title")}</h1>
          <p className="soft">{t("manage.lede")}</p>
        </div>
      </div>

      <div className="cols first" style={{ "--side": "304px" } as CSSProperties}>
        <div>
          <section className="blk">
            <h2>{t("manage.people")}</h2>
            <ReadNotice error={identities.error} what={t("read.people")} />
            <ReadNotice error={grants.error} what={t("read.grants")} />
            <ul className="list">
              {identities.data?.payload?.items.map((p) => {
                const theirs = grants.data?.payload?.filter((g) => g.person.id === p.id) ?? [];
                return (
                  <li key={p.id}>
                    <Link className="li" to="/people/$id" params={{ id: p.id }}>
                      <Avatar person={{ id: p.id, name: p.display_name }} />
                      <div>
                        <b>{p.display_name}</b>
                        <div className="small soft">{theirs.map((g) => `${g.action}: ${g.where}`).join(" · ")}</div>
                      </div>
                    </Link>
                  </li>
                );
              })}
            </ul>
            <Admit />
          </section>
          <section className="blk">
            <h2>{t("circle.rooms")}</h2>
            <ReadNotice error={rooms.error} what={t("read.rooms")} />
            <ul className="list">
              {rooms.data?.payload?.items.map((r) => (
                <li key={r.id}>
                  <Link className="li" to="/rooms/$id" params={{ id: r.id }}>
                    <div><b>{r.name ?? t("room.unnamed")}</b><div className="small soft">{platformName(r.platform)}</div></div>
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        </div>
        <div className="side">
          <section className="blk">
            <h2>{t("manage.health")}</h2>
            <ReadNotice error={health.error} what={t("read.health")} />
            <ul className="list">
              {health.data?.payload?.map((h) => (
                <li key={h.part}>
                  <div className="li">
                    <div>
                      <b>{h.part}</b>
                      <div className="small soft">{h.since ? `${h.detail} · ${age(h.since)}` : h.detail}</div>
                    </div>
                    {h.state === "working" ? (
                      <span className="st swap" style={{ color: "var(--ok)" }}><Check className="i" aria-hidden="true" />{t("manage.working")}</span>
                    ) : (
                      <span className="st swap soft"><CircleAlert className="i" aria-hidden="true" />{t(h.state === "down" ? "manage.down" : "manage.unknown")}</span>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </div>
      </div>
    </div>
  );
}

function Admit() {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [done, setDone] = useState(false);
  const { act, busy, failure } = useAct();
  if (!open) {
    return (
      <button className="b" style={{ marginTop: 8 }} onClick={() => setOpen(true)}>
        <Plus className="i" aria-hidden="true" />
        {t("manage.admit")}
      </button>
    );
  }
  return (
    <form
      className="card"
      style={{ marginTop: 8 }}
      onSubmit={async (e) => {
        e.preventDefault();
        setDone(await act(() => proposed.admit(name)));
      }}
    >
      <div className="field">
        <label htmlFor="admit-name">{t("manage.admitName")}</label>
        <input id="admit-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
      </div>
      <p className="small soft">{t("manage.admitNote")}</p>
      {failure}
      {done ? <p className="swap">{t("manage.admitted", { name })}</p> : <button className="b pri" disabled={busy}>{t("manage.admitGo")}</button>}
    </form>
  );
}
