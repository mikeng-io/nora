import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Switch } from "glisse";
import { Globe, KeyRound, MonitorSmartphone, ScanFace, SquareTerminal } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { Unavailable, Unserved, type Schemas } from "../api/client";
import { sampled } from "../api/demo";
import { proposed } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { discard, holdsText, unsent } from "../conversation/unsent";
import { Brand } from "../gate/Brand";
import { listed, t, tn } from "../i18n";
import { Pane, Row } from "../shell/panes";
import { platformName } from "../shell/people";
import { withProof } from "../shell/proof";
import { signedOut } from "../shell/session";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { settle, useActHere } from "./keyboard";

/** What is yours to control: where Nora knows you, how you get in, and what she may do. What has no route yet is drawn from the sample alone. */
export function Control() {
  return (
    <div className="panes">
      <Accounts />
      <Pane title={t("you.ways")}>
        <Devices />
        {sampled && <Passkeys />}
        <Clients />
      </Pane>
      <Pane title={t("you.choices")}>
        {sampled && <SocialReading />}
        <Recognition />
      </Pane>
    </div>
  );
}

/** One kind of thing in a card that holds several. */
function Part({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="kindof">
      <h3 tabIndex={-1}>{title}</h3>
      {note && <p className="small soft">{note}</p>}
      {children}
    </section>
  );
}

/** So many rows stand there before the rest is asked for. */
const FEW = 3;

/** The rows of a part. `leaving` is told when one is to be ended, for its neighbour may only be found while it stands there;
    what it gives takes the row off, once Nora said that it is over, and hands the keyboard on. */
function Rows<T extends { id: string }>({ of, children }: { of: T[]; children: (one: T, leaving: () => () => void) => ReactNode }) {
  const [all, setAll] = useState(false);
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const list = useRef<HTMLUListElement>(null);
  const there = of.filter((one) => !gone.has(one.id)), shown = all ? there : there.slice(0, FEW);
  const leaving = (id: string, at: number) => {
    const next = list.current?.children[at + 1]?.querySelector("button"), title = list.current?.closest("section")?.querySelector("h3");
    return () => {
      flushSync(() => setGone((was) => new Set(was).add(id)));
      settle(next?.isConnected ? next : title);
    };
  };
  const turn = () => {
    flushSync(() => setAll(!all));
    if (!all) list.current?.children[FEW]?.querySelector("button")?.focus();
  };
  return (
    <>
      <ul className="rows" ref={list}>{shown.map((one, at) => <li key={one.id}>{children(one, () => leaving(one.id, at))}</li>)}</ul>
      {there.length > FEW && <button className="b q sm" aria-expanded={all} onClick={turn}>{all ? t("you.showFewer") : tn("you.showAll", there.length)}</button>}
    </>
  );
}

/** `useActHere` for things that stand beside each other: `under` holds those under way, each until its own answer. */
function useEachHere() {
  const { act, failure } = useActHere();
  const [under, setUnder] = useState<ReadonlySet<string>>(new Set());
  const each = async (id: string, work: Parameters<typeof act>[0]) => {
    setUnder((was) => new Set(was).add(id));
    const done = await act(work);
    setUnder((was) => new Set([...was].filter((one) => one !== id)));
    return done;
  };
  return { each, under, failure };
}

/** Asks once more, with the keyboard on the answer that changes nothing. */
function Ask({ note, yes, no, busy, onYes, onNo }: { note: string; yes: string; no: string; busy: boolean; onYes: () => void; onNo: () => void }) {
  return (
    <div className="leave swap" role="alert">
      <p className="small">{note}</p>
      <div>
        <button className="b bad sm" disabled={busy} onClick={onYes}>{yes}</button>
        <button className="b q sm" autoFocus disabled={busy} onClick={onNo}>{no}</button>
      </div>
    </div>
  );
}

function Accounts() {
  const accounts = useQuery(q.accounts);
  return (
    <Pane title={t("you.accounts")}>
      <Held read={accounts} what={t("read.accounts")}>{({ items }) => <ul className="rows">{items.map((a) => <li key={a.id}><Row mark={<Brand of={a.platform} />} name={platformName(a.platform)} line={a.label ?? ""} /></li>)}</ul>}</Held>
    </Pane>
  );
}

function Devices() {
  const sessions = useQuery(q.sessions), client = useQueryClient();
  const [ending, setEnding] = useState<string | null>(null);
  /** Whether signing out waits for a word about what was not sent; false once they stayed. */
  const [warned, setWarned] = useState<boolean | null>(null);
  const { act, busy, failure } = useActHere();
  const own = unsent.use();
  const written = holdsText(own);
  const end = async (id: string, here: boolean, leaving: () => () => void) => {
    if (here && written && !warned) return setWarned(true);
    const away = leaving();
    setEnding(id);
    const done = await act(async (person) => {
      const said = await submit("/v1/management/operations", person, { kind: "end_session", subject: id });
      // It has ended already, which is what was asked for.
      return said.reason === "no_such_session" ? { outcome: "complete" } : said;
    });
    if (done && here) {
      if (own.who !== null) discard(own.who);
      return signedOut();
    }
    if (done) {
      // Nora said it is over, so it goes even when the list cannot be read right after.
      client.setQueryData(q.sessions.queryKey, (said) => said?.payload ? { ...said, payload: { ...said.payload, items: said.payload.items.filter((s) => s.id !== id) } } : said);
      away();
    }
    await client.invalidateQueries({ queryKey: q.sessions.queryKey });
  };
  return (
    <Part title={t("you.devices")}>
      {failure}
      <Held read={sessions} what={t("read.devices")}>{({ items }) => (
        <Rows of={[...items].sort((a, b) => Number(b.current) - Number(a.current))}>{(s, leaving) => (
          <>
            {/* Nora does not say what kind of device it is, so one mark stands for all. */}
            <Row
              mark={<MonitorSmartphone className="i" aria-hidden="true" />} here={s.current} id={`d-${s.id}`}
              name={s.current ? t("you.thisDevice") : t("you.otherDevice")} line={t(s.method === "code" ? "you.signedInCode" : "you.signedIn", { time: clock(s.opened_at) })}
            >
              {!(s.current && warned) && (
                <button className="b sm" aria-describedby={`d-${s.id} d-${s.id}-line`} autoFocus={s.current && warned === false} disabled={busy && ending === s.id} onClick={() => void end(s.id, s.current, leaving)}>
                  {s.current ? t("you.signOut") : t("you.endSession")}
                </button>
              )}
            </Row>
            {s.current && warned && <Ask note={t("you.unsent")} yes={t("you.signOutDiscard")} no={t("you.stay")} busy={busy && ending === s.id} onYes={() => void end(s.id, true, leaving)} onNo={() => setWarned(false)} />}
          </>
        )}</Rows>
      )}</Held>
    </Part>
  );
}

function Passkeys() {
  const passkeys = useQuery(q.passkeys), client = useQueryClient();
  /** The one that is asked about, and whether it still is; false once they kept it. */
  const [asked, setAsked] = useState<{ id: string; now: boolean } | null>(null);
  const { each, under, failure } = useEachHere();
  const remove = async (id: string, leaving: () => () => void) => {
    const away = leaving();
    if (await each(id, () => withProof(() => proposed.removePasskey(id)))) away();
    await client.invalidateQueries({ queryKey: q.passkeys.queryKey });
  };
  return (
    <Part title={t("you.passkeys")} note={t("you.passkeysNote")}>
      {failure}
      <Held read={passkeys} what={t("read.passkeys")} none={t("you.noPasskeys")}>{(all) => (
        <Rows of={all}>{(p, leaving) => (
          <>
            <Row mark={<KeyRound className="i" aria-hidden="true" />} id={`k-${p.id}`} name={p.label} line={t("you.added", { time: clock(p.added_at) })}>
              {!(asked?.id === p.id && asked.now) && <button className="b sm" aria-describedby={`k-${p.id} k-${p.id}-line`} autoFocus={asked?.id === p.id} disabled={under.has(p.id)} onClick={() => setAsked({ id: p.id, now: true })}>{t("you.remove")}</button>}
            </Row>
            {asked?.id === p.id && asked.now && <Ask note={t("you.passkeyOffNote")} yes={t("you.passkeyOffConfirm")} no={t("you.keep")} busy={under.has(p.id)} onYes={() => void remove(p.id, leaving)} onNo={() => setAsked({ id: p.id, now: false })} />}
          </>
        )}</Rows>
      )}</Held>
      <button className="b" disabled title={t("you.addPasskeyLater")}>
        <KeyRound className="i" aria-hidden="true" />
        {t("you.addPasskey")}
      </button>
    </Part>
  );
}

type App = Schemas["ClientSignInItem"];
/** One that this page has no words for yet is said to be there, and never by Nora's own name for it. */
const inWords = (kind: NonNullable<App["kinds"]>[number]) => t(`you.may.${kind}`) ?? t("you.mayOther");
const mayDo = (kinds: NonNullable<App["kinds"]>) => kinds.length ? t("you.mayDo", { what: listed([...new Set(kinds.map(inWords))]) }) : t("you.mayLook");

/** The apps that act for you. Until one was ever read, Nora does not say whether apps are off here or cannot be read just now, so the page says both. */
function Clients() {
  const clients = useQuery(q.clients), client = useQueryClient();
  const { each, under, failure } = useEachHere();
  const end = async (id: string, leaving: () => () => void) => {
    const away = leaving();
    const done = await each(id, async (person) => {
      const said = await submit("/v1/management/operations", person, { kind: "end_session", subject: id });
      // It has ended already, which is what was asked for.
      return said.reason === "no_such_session" ? { outcome: "complete" } : said;
    });
    if (done) {
      client.setQueryData(q.clients.queryKey, (said) => said?.payload ? { ...said, payload: { ...said.payload, items: said.payload.items.filter((c) => c.id !== id) } } : said);
      away();
    }
    await client.invalidateQueries({ queryKey: q.clients.queryKey });
  };
  const maybeOff = !clients.data && clients.error instanceof Unavailable && !(clients.error instanceof Unserved);
  return (
    <Part title={t("you.clients")} {...(!maybeOff && { note: t("you.clientsNote") })}>
      {failure}
      {maybeOff ? (
        <div className="maybe-off">
          <p className="small soft" role="status">{t("you.clientsMaybeOff")}</p>
          <button className="b q sm" disabled={clients.isFetching} onClick={() => void clients.refetch()}>{t("lost.again")}</button>
        </div>
      ) : <Held read={clients} what={t("read.clients")} none={t("you.noClients")}>{({ items }) => (
        <Rows of={items}>{(c, leaving) => (
          <Row mark={<SquareTerminal className="i" aria-hidden="true" />} id={`a-${c.id}`} name={t("you.clientNamed", { name: c.claimed_name })}
            line={<>{c.kinds === null ? <strong>{t("you.mayAll")}</strong> : mayDo(c.kinds)}<br />{t("you.clientSince", { time: clock(c.approved_at) })}</>}
          >
            <button className="b sm" aria-describedby={`a-${c.id} a-${c.id}-line`} disabled={under.has(c.id)} onClick={() => void end(c.id, leaving)}>{t("you.endClient")}</button>
          </Row>
        )}</Rows>
      )}</Held>}
    </Part>
  );
}

function SocialReading() {
  const choices = useQuery(q.choices), client = useQueryClient();
  const { act, busy, failure } = useActHere();
  const turn = async (on: boolean) => {
    await act(() => (on ? withProof(() => proposed.setSocialReading(on)) : proposed.setSocialReading(on)));
    await client.invalidateQueries({ queryKey: q.choices.queryKey });
  };
  return (
    <Held read={choices} what={t("read.choices")}>
      {({ social_reading: on }) => (
        <>
          <Row mark={<Globe className="i" aria-hidden="true" />} id="c-social" name={t("you.social")} line={t("you.socialNote")}>
            <Switch aria-labelledby="c-social" checked={on} disabled={busy} onCheckedChange={(to) => void turn(to)} />
          </Row>
          {failure}
        </>
      )}
    </Held>
  );
}

/** Whether Nora names you in pictures. Turning it off deletes what she learned of your face, so it is asked once more; turning it on needs proof that it is you. */
function Recognition() {
  const recognition = useQuery(q.recognition), client = useQueryClient();
  const [asked, setAsked] = useState(false);
  const { act, busy, failure } = useActHere();
  // The switch cannot hold the focus while the question stands, so it gets it back after.
  const lever = useRef<HTMLButtonElement>(null), owed = useRef(false);
  useEffect(() => {
    if (asked) owed.current = true;
    else if (owed.current && !busy) { owed.current = false; lever.current?.focus(); }
  }, [asked, busy]);
  const turn = async (to: "on" | "off") => {
    const done = await act((person) => withProof(() => submit("/v1/management/operations", person, { kind: to === "on" ? "turn_on_recognition" : "turn_off_recognition" })));
    setAsked(false);
    // Nora said it is done, so that stands even when she cannot be read right after.
    if (done) client.setQueryData(q.recognition.queryKey, { outcome: "ok", when: new Date().toISOString(), payload: { state: to, since: null } });
    await client.invalidateQueries({ queryKey: q.recognition.queryKey });
  };
  return (
    <Held read={recognition} what={t("read.recognition")}>
      {({ state }) => (
        <>
          <Row mark={<ScanFace className="i" aria-hidden="true" />} id="c-recognition" name={t("you.recognition")} line={t(`you.recognition.${state}`)}>
            {state !== "not_started" && <Switch ref={lever} aria-labelledby="c-recognition" checked={state === "on"} disabled={busy || asked} onCheckedChange={(to) => (to ? void turn("on") : setAsked(true))} />}
          </Row>
          {asked && <Ask note={t("you.recognition.offNote")} yes={t("you.recognition.offConfirm")} no={t("you.recognition.leave")} busy={busy} onYes={() => void turn("off")} onNo={() => setAsked(false)} />}
          {failure}
        </>
      )}
    </Held>
  );
}
