import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronDown, CircleHelp, Globe, KeyRound, Laptop, Lock, MessageCircle, Quote, ScanFace, Smartphone, SquareTerminal, UsersRound } from "lucide-react";
import { Switch } from "glisse";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import emblem from "../../../assets/nora-emblem.svg";
import { refers } from "../api/messages";
import type { Schemas } from "../api/client";
import { sampled } from "../api/demo";
import { proposed } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { askAbout, talk } from "../conversation/state";
import { discard, holdsText, unsent } from "../conversation/unsent";
import { Brand } from "../gate/Brand";
import { listed, parts, t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { Spool } from "../shell/icons";
import { Pane, Row } from "../shell/panes";
import { withProof } from "../shell/proof";
import { Avatar, platformName } from "../shell/people";
import { signedOut } from "../shell/session";
import { unitsOf } from "../threads/data";
import { Waiting } from "../shell/states";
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

/** Their shape is about as long as they are mostly, so that what stands below does not jump away from under a finger. */
const BELIEFS = 9;

/** What Nora believes about you, and what is yours to control. Only you see this page. */
export function YouPage() {
  const rooms = useQuery(q.rooms);
  const read = useMemo(() => rooms.data && unitsOf(rooms.data.payload?.items ?? []), [rooms.data]);
  // The rooms are let go of with anything that is lost. The beliefs go by a rule of their own, so meanwhile they stand without the rooms' names.
  const last = useRef<string[]>([]);
  if (read) last.current = read.map((u) => u.id);
  const units = read ?? (rooms.isPending ? last.current.map((id) => ({ id, rooms: [] })) : []);
  return (
    <div className="in wide">
      <Portrait />
      <ReadNotice error={rooms.error} what={t("read.beliefs")} />
      {rooms.isPending && !units.length && <Waiting what={t("read.beliefs")} many={BELIEFS} />}
      {units.map((u) => <Beliefs key={u.id} unit={u.id} named={units.length > 1 ? u.rooms.join(" · ") : null} />)}
      <div className="panes">
        <Choices />
        <Accounts />
        <Devices />
        <Passkeys />
        <Clients />
      </div>
      <div className="more">
        <Link className="b" to="/nora"><img src={emblem} alt="" />{t("nora.about")}</Link>
      </div>
    </div>
  );
}

type Claims = Schemas["claims.list"];
/** The list without one belief, as Nora gives it once its person called it wrong or had it forgotten. */
const without = (id: string) => (said?: Claims): Claims | undefined => said?.payload ? { ...said, payload: { ...said.payload, items: said.payload.items.filter((c) => c.id !== id) } } : said;
/** What stays on the page for this visit though Nora hides it: called wrong, so that it can still be forgotten, or spoken about without an answer, so that it can be tried again. */
type Kept = ReadonlyMap<string, { claim: Claim; wrong: boolean }>;
/** The list with what is kept, each where it stood; one that Nora still lists is as she tells it. */
function withKept(said: Claims, kept: Kept): Claims {
  if (!kept.size) return said;
  const listed = said.payload?.items ?? [], gone = [...kept.values()].map((k) => k.claim).filter((c) => !listed.some((l) => l.id === c.id));
  const items = [...listed, ...gone].sort((a, b) => Date.parse(b.asserted_at) - Date.parse(a.asserted_at));
  return { ...said, payload: { complete: true, next_cursor: null, order: "default", ...said.payload, items } };
}

/** Gives the keyboard a place where what it was on is gone. The window that asked for proof takes it along, so that one closes first. */
function settle(next: HTMLElement | null | undefined) {
  const give = () => { if (document.activeElement === document.body) next?.focus({ preventScroll: true }); };
  const window = document.querySelector("dialog[open]");
  if (window) window.addEventListener("close", () => setTimeout(give), { once: true });
  else give();
}

/** What Nora believes in one group of rooms. Two groups are two separate minds, so they are never mixed. */
function Beliefs({ unit, named }: { unit: string; named: string | null }) {
  const [kept, setKept] = useState<Kept>(new Map());
  const claims = useQuery({ ...q.claims(unit), select: useCallback((said: Claims) => withKept(said, kept), [kept]) });
  // Once Nora's list was let go of, what the page kept of it goes too.
  const gone = claims.data === undefined;
  useEffect(() => { if (gone) setKept(new Map()); }, [gone]);
  const keep = (claim: Claim, wrong: boolean | null) => setKept((was) => new Map([...was].filter(([id]) => id !== claim.id).concat(wrong === null ? [] : [[claim.id, { claim, wrong }]])));
  return (
    <>
      {named && <p className="tag">{named}</p>}
      <Held read={claims} what={t("read.beliefs")} many={BELIEFS} none={t("you.noBeliefs")}>{({ items }) => GROUPS.map((g) => {
        const held = items.filter(g.holds);
        return held.length > 0 && (
          <section className={`held ${g.how}`} key={g.title}>
            <header>
              <span className="tile">{g.mark}</span>
              <div><h2>{t(g.title)}</h2><p className="small soft">{t(g.note)}</p></div>
            </header>
            <ul className="slips">{held.map((c) => (
              <Belief key={c.id} claim={c} wrong={!!kept.get(c.id)?.wrong} keep={(wrong) => keep(c, wrong)} />
            ))}</ul>
          </section>
        );
      })}</Held>
    </>
  );
}

/** One belief, with what its person may do about it. `wrong` says that they called it so themselves; where somebody else did, Nora has yet to weigh it. */
function Belief({ claim, wrong, keep }: { claim: Claim; wrong: boolean; /** Keeps it on the page as called wrong or not; null no longer. */ keep: (wrong: boolean | null) => void }) {
  const [open, setOpen] = useState(false);
  const [forgetting, setForgetting] = useState<boolean | null>(null);
  const { act, busy, failure } = useAct();
  const client = useQueryClient(), slip = useRef<HTMLLIElement>(null), last = useRef<HTMLButtonElement>(null);
  /** What got no answer may have been carried out. */
  const unheard = useRef(new Set<string>());
  const tell = async (kind: "dispute" | "forget") => {
    let answer = "unavailable";
    // Nora may hide it before her answer is here.
    keep(wrong);
    const done = await act(async (person) => {
      const told = await withProof(() => submit("/v1/intake/operations", person, { kind, unit: claim.unit, subject: claim.id }));
      answer = told.outcome;
      return told;
    });
    if (answer === "unavailable") unheard.current.add(kind);
    else if (answer === "complete" || answer === "rejected") unheard.current.delete(kind);
    if (done) {
      const slips = [...document.querySelectorAll(".slip")], at = slips.indexOf(slip.current!);
      const next = kind === "dispute" ? last.current : (slips[at + 1] ?? slips[at - 1])?.querySelector<HTMLElement>("[aria-expanded]") ?? document.querySelector<HTMLElement>("main button");
      // Nora said that she hides it, so it is not shown again either where she cannot be read right after.
      client.setQueryData(q.claims(claim.unit).queryKey, without(claim.id));
      flushSync(() => keep(slip.current && kind === "dispute" ? true : null));
      settle(next);
      if (kind === "forget" && talk.about.get()?.id === claim.id) talk.about.set(null);
      // What rests on it may not stay on another page either.
      for (const key of ["graph", "thread"]) void client.resetQueries({ queryKey: [key] });
    } else keep(slip.current && (wrong || unheard.current.size) ? wrong : null);
    await client.invalidateQueries({ queryKey: ["claims"] });
  };
  return (
    <li className="slip" ref={slip}>
      <p className={wrong ? "belief gone" : "belief"}>{claim.text}</p>
      <div role="status">
        <div className="whence small soft swap" key={String(wrong)}>
          {wrong ? t("you.disputed") : (
            <>
              {claim.room ? <UsersRound className="i" aria-hidden="true" /> : <Lock className="i" aria-hidden="true" />}
              <span>{claim.room ?? t("you.privately")}</span>
              <span className="ago">{age(claim.asserted_at)}</span>
            </>
          )}
        </div>
      </div>
      {!wrong && claim.state === "disputed" && <p className="small soft">{t("you.questioned")}</p>}
      <div className="why" data-open={open} inert={!open}>
        <div>
          <ul>
            {claim.sources.map((s, i) => (
              <li key={i} className={s.said_by ? "src" : "src glimpse"}>
                {s.said_by && <Avatar person={s.said_by} />}
                <div>
                  <p>{s.text}</p>
                  <span className="small soft">{parts([s.said_by?.name, clock(s.said_at)])}</span>
                </div>
              </li>
            ))}
          </ul>
          {refers && <button className="b sm" onClick={() => askAbout({ kind: "row", id: claim.id, label: claim.text ?? "" })}>
            <MessageCircle className="i" aria-hidden="true" />
            {t("you.askWhy")}
          </button>}
        </div>
      </div>
      {forgetting && <p className="small soft">{t("you.forgetNote")}</p>}
      {failure}
      <div className="r">
        <button className="b q sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t("you.hideWhy") : t("you.why")}<ChevronDown className="i turn" aria-hidden="true" /></button>
        <span className="sp" />
        {!wrong && !forgetting && <button className="b q sm" disabled={busy} onClick={() => void tell("dispute")}>{t("you.wrong")}</button>}
        {forgetting ? (
          <>
            <button className="b q sm" autoFocus onClick={() => setForgetting(false)}>{t("you.keep")}</button>
            <button className="b bad sm" disabled={busy} onClick={() => void tell("forget")}>{t("you.forgetConfirm")}</button>
          </>
        ) : (
          <button ref={last} className="b q sm" autoFocus={forgetting === false} onClick={() => setForgetting(true)}>{t("you.forget")}</button>
        )}
      </div>
    </li>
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
              <Switch aria-labelledby="c-social" checked={on} disabled={busy} onCheckedChange={(to) => void act(() => proposed.setSocialReading(to))} />
            </Row>
            {failure}
          </>
        )}
      </Held>
      <Recognition />
    </Pane>
  );
}

/** Whether Nora names you in pictures. Turning it off deletes what she learned of your face, so it is asked once more; turning it on needs proof that it is you. */
function Recognition() {
  const recognition = useQuery(q.recognition), client = useQueryClient();
  const [asked, setAsked] = useState(false);
  const { act, busy, failure } = useAct();
  // The switch cannot hold the focus while the question stands, so the question takes it and gives it back.
  const lever = useRef<HTMLButtonElement>(null), leave = useRef<HTMLButtonElement>(null), owed = useRef(false);
  useEffect(() => {
    if (asked) { owed.current = true; leave.current?.focus(); }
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
          {asked && (
            <div className="leave swap" role="alert">
              <p className="small">{t("you.recognition.offNote")}</p>
              <div>
                <button className="b bad sm" disabled={busy} onClick={() => void turn("off")}>{t("you.recognition.offConfirm")}</button>
                <button ref={leave} className="b q sm" disabled={busy} onClick={() => setAsked(false)}>{t("you.recognition.leave")}</button>
              </div>
            </div>
          )}
          {failure}
        </>
      )}
    </Held>
  );
}

function Accounts() {
  const accounts = useQuery(q.accounts);
  return (
    <Pane title={t("you.accounts")} note={t("you.accountsNote")}>
      <Held read={accounts} what={t("read.accounts")}>{({ items }) => items.map((a) => <Row key={a.id} mark={<Brand of={a.platform} />} name={platformName(a.platform)} line={a.label ?? ""} />)}</Held>
    </Pane>
  );
}

function Devices() {
  const sessions = useQuery(q.sessions), client = useQueryClient();
  const [ending, setEnding] = useState<string | null>(null);
  const [warned, setWarned] = useState(false);
  const { act, busy, failure } = useAct();
  const own = unsent.use();
  const written = holdsText(own);
  const end = async (id: string, here: boolean) => {
    if (here && written && !warned) return setWarned(true);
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
    // Nora said it is over, so it goes even when the list cannot be read right after.
    if (done) client.setQueryData(q.sessions.queryKey, (said) => said?.payload ? { ...said, payload: { ...said.payload, items: said.payload.items.filter((s) => s.id !== id) } } : said);
    await client.invalidateQueries({ queryKey: q.sessions.queryKey });
  };
  return (
    <Pane title={t("you.devices")}>
      {failure}
      <Held read={sessions} what={t("read.devices")}>{({ items }) => items.map((s) => (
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
      ))}</Held>
    </Pane>
  );
}

/** What a client may read, in words; a kind this list does not know is shown as it came. */
const KINDS: Record<string, MessageKey> = { graph: "you.kind.graph", files: "you.kind.documents" };

function Clients() {
  const clients = useQuery(q.clients);
  const { act, busy, failure } = useAct();
  return (
    <Pane title={t("you.clients")} note={t("you.clientsNote")}>
      {failure}
      <Held read={clients} what={t("read.clients")} none={t("you.noClients")}>{(all) => all.map((c) => (
        <Row
          key={c.id} mark={<SquareTerminal className="i" aria-hidden="true" />} name={c.client}
          line={[t("you.clientKinds", { kinds: listed(c.kinds.map((k) => (KINDS[k] ? t(KINDS[k]) : k))) }), c.last_used ? t("you.lastUsed", { age: age(c.last_used) }) : null].filter(Boolean).join(" · ")}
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
      {sampled && (
        <button className="b" disabled title={t("you.addPasskeyLater")}>
          <KeyRound className="i" aria-hidden="true" />
          {t("you.addPasskey")}
        </button>
      )}
    </Pane>
  );
}
