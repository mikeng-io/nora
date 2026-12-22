import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { KeyRound, Laptop, MessageCircle, Settings, SlidersHorizontal, Smartphone } from "lucide-react";
import { useMemo, useState, type CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { api } from "../api/client";
import { proposed, type Act } from "../api/proposed";
import { q } from "../api/queries";
import type { Schemas } from "../api/client";
import { askAbout } from "../conversation/state";
import { discard, holdsText, unsent } from "../conversation/unsent";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { platformName } from "../shell/people";
import { signedOut, useMe } from "../shell/session";
import { unitsOf } from "../threads/data";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";

type Claim = Schemas["ClaimItem"];

/** What you said comes first, then what Nora made of it, then what she only guesses. */
const GROUPS: { title: MessageKey; note: MessageKey; holds: (c: Claim) => boolean }[] = [
  { title: "you.told", note: "you.toldNote", holds: (c) => c.part !== "guess" && c.reasoning === "told" },
  { title: "you.worked", note: "you.workedNote", holds: (c) => c.part !== "guess" && c.reasoning !== "told" },
  { title: "you.guesses", note: "you.guessesNote", holds: (c) => c.part === "guess" },
];

/** What Nora believes about you, and what is yours to control. Only you see this page. */
export function YouPage() {
  const rooms = useQuery(q.rooms);
  const mayManage = useMe()?.may_manage ?? false;
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("you.title")}</h1>
          <p className="soft">{t("you.lede")}</p>
        </div>
      </div>
      <div className="cols" style={{ "--side": "304px" } as CSSProperties}>
        <div>
          <ReadNotice error={rooms.error} what={t("read.beliefs")} />
          {units.map((u) => <Beliefs key={u.id} unit={u.id} named={units.length > 1 ? u.rooms.join(" · ") : null} />)}
        </div>
        <div className="side">
          <Choices />
          <Accounts />
          <Devices />
          <Passkeys />
          <Clients />
          <div className="more">
            {mayManage && <Link className="b" to="/manage"><SlidersHorizontal className="i" aria-hidden="true" />{t("nav.manage")}</Link>}
            <Link className="b" to="/settings"><Settings className="i" aria-hidden="true" />{t("nav.settings")}</Link>
            <Link className="b" to="/nora"><img src={emblem} alt="" />{t("nora.about")}</Link>
          </div>
        </div>
      </div>
    </div>
  );
}

/** What Nora believes in one group of rooms. Two groups are two separate minds, so they are never mixed. */
function Beliefs({ unit, named }: { unit: string; named: string | null }) {
  return (
    <>
      {named && <p className="tag">{named}</p>}
      <Held read={useQuery(q.claims(unit))} what={t("read.beliefs")} none={t("you.noBeliefs")}>{({ items }) => GROUPS.map((g) => {
        const held = items.filter(g.holds);
        return held.length > 0 && (
          <section className="blk" key={g.title}>
            <h2>{t(g.title)}</h2>
            <p className="small soft">{t(g.note)}</p>
            <ul className="list">{held.map((c) => <Belief key={c.id} claim={c} />)}</ul>
          </section>
        );
      })}</Held>
    </>
  );
}

function Belief({ claim }: { claim: Claim }) {
  const [open, setOpen] = useState(false);
  const [forgetting, setForgetting] = useState(false);
  const { act, busy, failure } = useAct();
  const disputed = claim.state === "disputed";
  return (
    <li className="bel">
      <div className={disputed ? "gone" : undefined}>{claim.text}</div>
      <div className="small soft swap" key={claim.state}>
        {disputed ? t("you.disputed") : [claim.room ?? t("you.privately"), age(claim.asserted_at)].join(" · ")}
      </div>
      <div className="r">
        <button className="b q sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t("you.hideWhy") : t("you.why")}</button>
        {!disputed && <button className="b q sm" disabled={busy} onClick={() => void act(() => proposed.dispute(claim.id))}>{t("you.wrong")}</button>}
        {forgetting ? (
          <button className="b bad sm" disabled={busy} onClick={() => void act(() => proposed.forget(claim.id))}>{t("you.forgetConfirm")}</button>
        ) : (
          <button className="b q sm" onClick={() => setForgetting(true)}>{t("you.forget")}</button>
        )}
      </div>
      {forgetting && <p className="small soft" style={{ marginTop: 4 }}>{t("you.forgetNote")}</p>}
      {failure}
      <div className="why" data-open={open} inert={!open}>
        <div>
          <ul>
            {claim.sources.map((s, i) => (
              <li key={i} className="small">
                {s.said_by ? `“${s.text}” · ${s.said_by.name}, ${clock(s.said_at)}` : `${s.text} · ${clock(s.said_at)}`}
              </li>
            ))}
          </ul>
          <button className="b q sm" style={{ marginTop: 8 }} onClick={() => askAbout({ kind: "row", id: claim.id, label: claim.text ?? "" })}>
            <MessageCircle className="i" aria-hidden="true" />
            {t("you.askWhy")}
          </button>
        </div>
      </div>
    </li>
  );
}

function Toggle({ id, label, note, on, busy, onChange }: { id: string; label: string; note: string; on: boolean; busy: boolean; onChange: (on: boolean) => void }) {
  return (
    <div className="li">
      <div>
        <b id={id}>{label}</b>
        <div className="small soft">{note}</div>
      </div>
      <button className="sw" role="switch" aria-checked={on} aria-labelledby={id} disabled={busy} onClick={() => onChange(!on)} />
    </div>
  );
}

function Choices() {
  const choices = useQuery(q.choices);
  const { act, busy, failure } = useAct();
  return (
    <div className="blk">
      <h2>{t("you.choices")}</h2>
      <Held read={choices} what={t("read.choices")}>
        {({ social_reading }) => (
          <ul className="list">
            <li>
              <Toggle id="c-social" label={t("you.social")} note={t("you.socialNote")} on={social_reading} busy={busy} onChange={(on) => void act(() => proposed.setSocialReading(on))} />
              {failure}
            </li>
          </ul>
        )}
      </Held>
    </div>
  );
}

function Accounts() {
  const accounts = useQuery(q.accounts);
  return (
    <div className="blk">
      <h2>{t("you.accounts")}</h2>
      <p className="small soft">{t("you.accountsNote")}</p>
      <ReadNotice error={accounts.error} what={t("read.accounts")} />
      <ul className="list">
        {accounts.data?.payload?.items.map((a) => (
          <li key={a.id}>
            <div className="li">
              <MessageCircle className="i" aria-hidden="true" />
              <div><b>{platformName(a.platform)}</b><div className="small soft">{a.label ?? ""}</div></div>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Devices() {
  const sessions = useQuery(q.sessions);
  const [ending, setEnding] = useState<string | null>(null);
  const [warned, setWarned] = useState(false);
  const { act, busy, failure } = useAct();
  const own = unsent.use();
  const written = holdsText(own);
  const end = async (id: string, here: boolean) => {
    if (here && written && !warned) return setWarned(true);
    setEnding(id);
    const done = await act(async (): Promise<Act> => {
      const { data } = await api.POST("/v1/management/operations", { body: { id: crypto.randomUUID(), kind: "end_session", subject: id } });
      const outcome = data?.payload?.outcome;
      return { outcome: outcome === "complete" || outcome === "rejected" ? outcome : "unavailable" };
    });
    if (!done || !here) return;
    if (own.who !== null) discard(own.who);
    signedOut();
  };
  return (
    <div className="blk">
      <h2>{t("you.devices")}</h2>
      <ReadNotice error={sessions.error} what={t("read.devices")} />
      {failure}
      <ul className="list">
        {sessions.data?.payload?.items.map((s) => (
          <li key={s.id}>
            <div className="li">
              {s.current ? <Smartphone className="i" aria-hidden="true" /> : <Laptop className="i" aria-hidden="true" />}
              <div>
                <b>{s.current ? t("you.thisDevice") : t("you.otherDevice")}</b>
                <div className="small soft">
                  {t(s.method === "code" ? "you.signedInCode" : "you.signedIn", { time: clock(s.opened_at) })}
                </div>
              </div>
              {!(s.current && warned) && (
                <button className="b sm" disabled={busy && ending === s.id} onClick={() => void end(s.id, s.current)}>
                  {s.current ? t("you.signOut") : t("you.endSession")}
                </button>
              )}
            </div>
            {s.current && warned && (
              <div className="swap" role="alert" style={{ paddingBottom: 12 }}>
                <p className="small">{t("you.unsent")}</p>
                <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
                  <button className="b bad sm" disabled={busy && ending === s.id} onClick={() => void end(s.id, true)}>{t("you.signOutDiscard")}</button>
                  <button className="b q sm" onClick={() => setWarned(false)}>{t("you.stay")}</button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** What a client may read, in words; a kind this list does not know is shown as it came. */
const KINDS: Record<string, MessageKey> = { graph: "you.kind.graph", documents: "you.kind.documents" };

function Clients() {
  const clients = useQuery(q.clients);
  const { act, busy, failure } = useAct();
  return (
    <div className="blk">
      <h2>{t("you.clients")}</h2>
      <p className="small soft">{t("you.clientsNote")}</p>
      {failure}
      <Held read={clients} what={t("read.clients")} none={t("you.noClients")}>{(all) => <ul className="list">
        {all.map((c) => (
          <li key={c.id}>
            <div className="li">
              <div>
                <b>{c.client}</b>
                <div className="small soft">
                  {[t("you.clientKinds", { kinds: c.kinds.map((k) => (KINDS[k] ? t(KINDS[k]) : k)).join(", ") }), c.last_used ? t("you.lastUsed", { age: age(c.last_used) }) : null].filter(Boolean).join(" · ")}
                </div>
              </div>
              <button className="b sm" disabled={busy} onClick={() => void act(() => proposed.endClient(c.id))}>{t("you.endClient")}</button>
            </div>
          </li>
        ))}
      </ul>}</Held>
    </div>
  );
}

function Passkeys() {
  const passkeys = useQuery(q.passkeys);
  const [confirm, setConfirm] = useState<string | null>(null);
  const { act, busy, failure } = useAct();
  return (
    <div className="blk">
      <h2>{t("you.passkeys")}</h2>
      <p className="small soft">{t("you.passkeysNote")}</p>
      {failure}
      <Held read={passkeys} what={t("read.passkeys")} none={t("you.noPasskeys")}>{(all) => <ul className="list">
        {all.map((p) => (
          <li key={p.id}>
            <div className="li">
              <KeyRound className="i" aria-hidden="true" />
              <div><b>{p.label}</b><div className="small soft">{t("you.added", { time: clock(p.added_at) })}</div></div>
              {confirm === p.id ? (
                <button className="b bad sm" disabled={busy} onClick={() => void act(() => proposed.removePasskey(p.id))}>{t("you.proveAndRemove")}</button>
              ) : (
                <button className="b sm" onClick={() => setConfirm(p.id)}>{t("you.remove")}</button>
              )}
            </div>
          </li>
        ))}
      </ul>}</Held>
      <button className="b" style={{ marginTop: 8 }} disabled title={t("you.addPasskeyLater")}>
        <KeyRound className="i" aria-hidden="true" />
        {t("you.addPasskey")}
      </button>
    </div>
  );
}
