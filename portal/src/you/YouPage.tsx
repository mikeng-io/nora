import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronDown, CircleHelp, Globe, KeyRound, Laptop, Lock, MessageCircle, Quote, Settings, SlidersHorizontal, Smartphone, SquareTerminal, UsersRound } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { api } from "../api/client";
import { proposed, type Act } from "../api/proposed";
import { q } from "../api/queries";
import type { Schemas } from "../api/client";
import { askAbout } from "../conversation/state";
import { discard, holdsText, unsent } from "../conversation/unsent";
import { Brand } from "../gate/Brand";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { Spool } from "../shell/icons";
import { Avatar, platformName } from "../shell/people";
import { signedOut, useMe } from "../shell/session";
import { unitsOf } from "../threads/data";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { Portrait } from "./Portrait";

type Claim = Schemas["ClaimItem"];

/** What you said comes first, then what Nora made of it, then what she only guesses. Each is drawn as sure as it is. */
const GROUPS: { how: "told" | "worked" | "guess"; mark: ReactNode; title: MessageKey; note: MessageKey; holds: (c: Claim) => boolean }[] = [
  { how: "told", mark: <Quote className="i" aria-hidden="true" />, title: "you.told", note: "you.toldNote", holds: (c) => c.part !== "guess" && c.reasoning === "told" },
  { how: "worked", mark: <Spool />, title: "you.worked", note: "you.workedNote", holds: (c) => c.part !== "guess" && c.reasoning !== "told" },
  { how: "guess", mark: <CircleHelp className="i" aria-hidden="true" />, title: "you.guesses", note: "you.guessesNote", holds: (c) => c.part === "guess" },
];

/** What Nora believes about you, and what is yours to control. Only you see this page. */
export function YouPage() {
  const rooms = useQuery(q.rooms);
  const mayManage = useMe()?.may_manage ?? false;
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  return (
    <div className="in wide">
      <Portrait />
      <ReadNotice error={rooms.error} what={t("read.beliefs")} />
      {units.map((u) => <Beliefs key={u.id} unit={u.id} named={units.length > 1 ? u.rooms.join(" · ") : null} />)}
      <div className="panes">
        <Choices />
        <Accounts />
        <Devices />
        <Passkeys />
        <Clients />
      </div>
      <div className="more">
        {mayManage && <Link className="b" to="/manage"><SlidersHorizontal className="i" aria-hidden="true" />{t("nav.manage")}</Link>}
        <Link className="b" to="/settings"><Settings className="i" aria-hidden="true" />{t("nav.settings")}</Link>
        <Link className="b" to="/nora"><img src={emblem} alt="" />{t("nora.about")}</Link>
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
          <section className={`held ${g.how}`} key={g.title}>
            <header>
              <span className="tile">{g.mark}</span>
              <div><h2>{t(g.title)}</h2><p className="small soft">{t(g.note)}</p></div>
            </header>
            <ul className="slips">{held.map((c) => <Belief key={c.id} claim={c} />)}</ul>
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
    <li className="slip" data-disputed={disputed || undefined}>
      <p className={disputed ? "belief gone" : "belief"}>{claim.text}</p>
      <div className="whence small soft swap" key={claim.state}>
        {disputed ? t("you.disputed") : (
          <>
            {claim.room ? <UsersRound className="i" aria-hidden="true" /> : <Lock className="i" aria-hidden="true" />}
            <span>{claim.room ?? t("you.privately")}</span>
            <span className="ago">{age(claim.asserted_at)}</span>
          </>
        )}
      </div>
      <div className="why" data-open={open} inert={!open}>
        <div>
          <ul>
            {claim.sources.map((s, i) => (
              <li key={i} className={s.said_by ? "src" : "src glimpse"}>
                {s.said_by && <Avatar person={s.said_by} />}
                <div>
                  <p>{s.text}</p>
                  <span className="small soft">{[s.said_by?.name, clock(s.said_at)].filter(Boolean).join(", ")}</span>
                </div>
              </li>
            ))}
          </ul>
          <button className="b sm" onClick={() => askAbout({ kind: "row", id: claim.id, label: claim.text ?? "" })}>
            <MessageCircle className="i" aria-hidden="true" />
            {t("you.askWhy")}
          </button>
        </div>
      </div>
      {forgetting && <p className="small soft">{t("you.forgetNote")}</p>}
      {failure}
      <div className="r">
        <button className="b q sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t("you.hideWhy") : t("you.why")}<ChevronDown className="i turn" aria-hidden="true" /></button>
        <span className="sp" />
        {!disputed && !forgetting && <button className="b q sm" disabled={busy} onClick={() => void act(() => proposed.dispute(claim.id))}>{t("you.wrong")}</button>}
        {forgetting ? (
          <>
            <button className="b q sm" onClick={() => setForgetting(false)}>{t("you.keep")}</button>
            <button className="b bad sm" disabled={busy} onClick={() => void act(() => proposed.forget(claim.id))}>{t("you.forgetConfirm")}</button>
          </>
        ) : (
          <button className="b q sm" onClick={() => setForgetting(true)}>{t("you.forget")}</button>
        )}
      </div>
    </li>
  );
}

/** One matter that is yours to control. */
function Pane({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="pane">
      <h2>{title}</h2>
      {note && <p className="small soft">{note}</p>}
      {children}
    </section>
  );
}

/** One thing in a pane: its mark, what it is, and what can be done with it. */
function Row({ mark, name, id, line, here = false, children }: { mark: ReactNode; name: string; id?: string; line: string; here?: boolean; children?: ReactNode }) {
  return (
    <div className="row1">
      <span className="tile" data-here={here || undefined}>{mark}</span>
      <div><b id={id}>{name}</b><div className="small soft">{line}</div></div>
      {children}
    </div>
  );
}

function Choices() {
  const choices = useQuery(q.choices);
  const { act, busy, failure } = useAct();
  return (
    <Pane title={t("you.choices")}>
      <Held read={choices} what={t("read.choices")}>
        {({ social_reading: on }) => (
          <>
            <Row mark={<Globe className="i" aria-hidden="true" />} id="c-social" name={t("you.social")} line={t("you.socialNote")}>
              <button className="sw" role="switch" aria-checked={on} aria-labelledby="c-social" disabled={busy} onClick={() => void act(() => proposed.setSocialReading(!on))} />
            </Row>
            {failure}
          </>
        )}
      </Held>
    </Pane>
  );
}

function Accounts() {
  const accounts = useQuery(q.accounts);
  return (
    <Pane title={t("you.accounts")} note={t("you.accountsNote")}>
      <ReadNotice error={accounts.error} what={t("read.accounts")} />
      {accounts.data?.payload?.items.map((a) => <Row key={a.id} mark={<Brand of={a.platform} />} name={platformName(a.platform)} line={a.label ?? ""} />)}
    </Pane>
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
    <Pane title={t("you.devices")}>
      <ReadNotice error={sessions.error} what={t("read.devices")} />
      {failure}
      {sessions.data?.payload?.items.map((s) => (
        <div key={s.id}>
          <Row
            mark={s.current ? <Smartphone className="i" aria-hidden="true" /> : <Laptop className="i" aria-hidden="true" />} here={s.current}
            name={s.current ? t("you.thisDevice") : t("you.otherDevice")} line={t(s.method === "code" ? "you.signedInCode" : "you.signedIn", { time: clock(s.opened_at) })}
          >
            {!(s.current && warned) && (
              <button className="b sm" disabled={busy && ending === s.id} onClick={() => void end(s.id, s.current)}>
                {s.current ? t("you.signOut") : t("you.endSession")}
              </button>
            )}
          </Row>
          {s.current && warned && (
            <div className="leave swap" role="alert">
              <p className="small">{t("you.unsent")}</p>
              <div>
                <button className="b bad sm" disabled={busy && ending === s.id} onClick={() => void end(s.id, true)}>{t("you.signOutDiscard")}</button>
                <button className="b q sm" onClick={() => setWarned(false)}>{t("you.stay")}</button>
              </div>
            </div>
          )}
        </div>
      ))}
    </Pane>
  );
}

/** What a client may read, in words; a kind this list does not know is shown as it came. */
const KINDS: Record<string, MessageKey> = { graph: "you.kind.graph", documents: "you.kind.documents" };

function Clients() {
  const clients = useQuery(q.clients);
  const { act, busy, failure } = useAct();
  return (
    <Pane title={t("you.clients")} note={t("you.clientsNote")}>
      {failure}
      <Held read={clients} what={t("read.clients")} none={t("you.noClients")}>{(all) => all.map((c) => (
        <Row
          key={c.id} mark={<SquareTerminal className="i" aria-hidden="true" />} name={c.client}
          line={[t("you.clientKinds", { kinds: c.kinds.map((k) => (KINDS[k] ? t(KINDS[k]) : k)).join(", ") }), c.last_used ? t("you.lastUsed", { age: age(c.last_used) }) : null].filter(Boolean).join(" · ")}
        >
          <button className="b sm" disabled={busy} onClick={() => void act(() => proposed.endClient(c.id))}>{t("you.endClient")}</button>
        </Row>
      ))}</Held>
    </Pane>
  );
}

function Passkeys() {
  const passkeys = useQuery(q.passkeys);
  const [confirm, setConfirm] = useState<string | null>(null);
  const { act, busy, failure } = useAct();
  return (
    <Pane title={t("you.passkeys")} note={t("you.passkeysNote")}>
      {failure}
      <Held read={passkeys} what={t("read.passkeys")} none={t("you.noPasskeys")}>{(all) => all.map((p) => (
        <Row key={p.id} mark={<KeyRound className="i" aria-hidden="true" />} name={p.label} line={t("you.added", { time: clock(p.added_at) })}>
          {confirm === p.id ? (
            <button className="b bad sm" disabled={busy} onClick={() => void act(() => proposed.removePasskey(p.id))}>{t("you.proveAndRemove")}</button>
          ) : (
            <button className="b sm" onClick={() => setConfirm(p.id)}>{t("you.remove")}</button>
          )}
        </Row>
      ))}</Held>
      <button className="b" disabled title={t("you.addPasskeyLater")}>
        <KeyRound className="i" aria-hidden="true" />
        {t("you.addPasskey")}
      </button>
    </Pane>
  );
}
