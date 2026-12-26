import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronDown, Lock, MessageCircle, UsersRound } from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import emblem from "../../../assets/nora-emblem.svg";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { askAbout, talk } from "../conversation/state";
import { parts, t, type MessageKey } from "../i18n";
import { useNow } from "../now";
import { withProof } from "../shell/proof";
import { beyond, called } from "../threads/called";
import { useRoomName } from "../shell/rooms";
import { useAsks, useUnits } from "../threads/data";
import { Evidence } from "../threads/Evidence";
import { First } from "../shell/First";
import { Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age } from "../time";
import { Control } from "./Control";
import { settle, useActHere } from "./keyboard";
import { Portrait } from "./Portrait";
import { profileOf, type Said } from "./profile";
import { Button, buttonVariants } from "@portal/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@portal/ui/tabs";
import { cn } from "cn";
import { VIEWS, type View } from "./views";

type Claim = Schemas["ClaimItem"];

/** How sure Nora can be: of what you said, of what she made of it, and of what she only guesses. */
const GROUPS: { how: "told" | "worked" | "guess"; title: MessageKey; note: MessageKey }[] = [
  { how: "told", title: "you.told", note: "you.toldNote" },
  { how: "worked", title: "you.worked", note: "you.workedNote" },
  { how: "guess", title: "you.guesses", note: "you.guessesNote" },
];

/** Their shape is about as long as they are mostly, so that what stands below does not jump away from under a finger. */
const BELIEFS = 9;

/** What Nora believes about you, and what is yours to control. Only you see this page. */
export function YouPage({ view, show }: { view: View; show: (view: View) => void }) {
  // The other side is a dozen reads and as much to draw, so it is there once a hand or the keyboard comes to what leads to it.
  const [both, setBoth] = useState(false), came = useRef(view).current;
  if (!both && view !== came) setBoth(true);
  const is = (side: View) => both || view === side;
  return (
    <div className="in wide">
      <Portrait />
      <Tabs value={view} onValueChange={(v) => show(v as View)}>
        <div className="sides" onPointerEnter={() => setBoth(true)} onFocus={() => setBoth(true)}>
          <TabsList activateOnFocus aria-label={t("you.views")}>{VIEWS.map((v) => <TabsTrigger key={v} value={v}>{t(`you.view.${v}`)}</TabsTrigger>)}</TabsList>
        </div>
        {/* The one that is not shown goes on watching what it holds: what nobody watches is let go of at the first notice of a loss, with what was said about it. */}
        <TabsContent keepMounted tabIndex={-1} value="beliefs" className="believed">{is("beliefs") && <Believed />}</TabsContent>
        <TabsContent keepMounted tabIndex={-1} value="control">{is("control") && <Control />}</TabsContent>
        <div className="more">
          <Link to="/nora" data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}><img src={emblem} alt="" />{t("nora.about")}</Link>
        </div>
      </Tabs>
    </div>
  );
}

function Believed() {
  const { units, again, answered, complete, error } = useUnits();
  /** The groups in which she believes nothing. Only where that is all of them the page is empty. */
  const [bare, setBare] = useState<ReadonlySet<string>>(new Set());
  const tell = useCallback((unit: string, none: boolean) => setBare((was) => (was.has(unit) === none ? was : new Set(none ? [...was, unit] : [...was].filter((u) => u !== unit)))), []);
  const empty = (answered || again) && complete && units.every((u) => bare.has(u.id));
  return (
    <>
      <ReadNotice error={error} what={t("read.beliefs")} />
      {!answered && !again && !error && <Waiting what={t("read.beliefs")} many={BELIEFS} />}
      {empty && <Unknown />}
      {units.map((u) => <Beliefs key={u.id} unit={u.id} named={units.length > 1 && !empty ? u.name : null} none={empty ? <></> : <p className="small soft">{t("you.noneHere")}</p>} tell={tell} />)}
      {answered && !complete && <p className="small soft">{t("read.partly")}</p>}
    </>
  );
}

/** How a belief of each kind is tied, as in the graph: whole, with a hole, and an open loop. */
const TIED = [<circle key="told" cx="20" cy="20" r="11" />, <circle key="worked" className="holed" cx="20" cy="20" r="8.5" />, <path key="guess" className="loop" d="M0 20C10 20 12 24 18 27 27 31 32 22 27 15 21 8 11 12 12 20 13 28 26 28 40 20" />];

/** Nora believes nothing about them yet: how she comes to, and the three kinds of it that will stand here. */
const Unknown = () => (
  <First of="you" title="you.noBeliefs">
    <p className="soft">{t("you.noBeliefsBrings")}</p>
    <ol className="kinds-to-come">{GROUPS.map((g, i) => (
      <li key={g.how}>
        <svg viewBox="0 0 40 40" aria-hidden="true">{TIED[i]}</svg>
        <h3>{t(g.title)}</h3><p className="small soft">{t(g.note)}</p>
      </li>
    ))}<li className="tie" aria-hidden="true" /></ol>
  </First>
);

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

/** What Nora believes in one group of rooms. Two groups are two separate minds, so they are never mixed. */
function Beliefs({ unit, named, none, tell }: { unit: string; named: string | null; none: ReactNode; /** Says whether there is nothing here, what the page kept included. */ tell: (unit: string, none: boolean) => void }) {
  const [kept, setKept] = useState<Kept>(new Map()), now = useNow();
  const claims = useQuery({ ...q.claims(unit), select: useCallback((said: Claims) => withKept(said, kept), [kept]) });
  // Once Nora's list was let go of, what the page kept of it goes too.
  const gone = claims.data === undefined;
  useEffect(() => { if (gone) setKept(new Map()); }, [gone]);
  const list = claims.data?.payload, bare = !gone && !list?.items.length && list?.complete !== false;
  useLayoutEffect(() => tell(unit, bare), [tell, unit, bare]);
  /** Only a try that begins puts one there, so an answer brings back nothing that was let go of meanwhile. */
  const keep = (claim: Claim, wrong: boolean | null, begins: boolean) => setKept((was) => !begins && !was.has(claim.id) ? was : new Map([...was].filter(([id]) => id !== claim.id).concat(wrong === null ? [] : [[claim.id, { claim, wrong }]])));
  return (
    <>
      {named && <p className="tag">{named}</p>}
      <Held read={claims} what={t("read.beliefs")} many={BELIEFS} none={none}>{({ items }) => profileOf(items, now).map(({ kind, fields }) => (
        <section className="held" data-kind={kind} key={kind}>
          <h2>{t(`you.part.${kind}`)}</h2>
          {kind === "guesses" && <p className="small soft">{t("you.guessesNote")}</p>}
          {fields.map(({ label, said }) => {
            const line = (s: Said): ReactNode => (
              <Belief key={s.claim.id} said={s} wrong={!!kept.get(s.claim.id)?.wrong} keep={(wrong, begins = false) => keep(s.claim, wrong, begins)}>{s.parts.map(line)}</Belief>
            );
            const lines = said.map(line);
            return <div className={label ? "labelled" : undefined} key={label ?? ""}>{label && <h3>{label}</h3>}<ul className="slips">{lines}</ul></div>;
          })}
        </section>
      ))}</Held>
    </>
  );
}

/** How Nora came to it and how sure she is of it. */
const sure = ({ part, reasoning, confidence }: Claim) => parts([
  t(part === "guess" || reasoning === "abduced" ? "you.how.guess" : reasoning === "told" ? "you.how.told" : "you.how.worked"), confidence && t(`you.sure.${confidence}`),
]);

/** One belief: what it says at a glance, and under it her whole note with what its person may do about it. `wrong` says that they called it so themselves; where somebody else did, Nora has yet to weigh it. */
function Belief({ said: { claim, glance, when }, wrong, keep, children }: { said: Said; wrong: boolean; /** The parts of the same matter, each a belief of its own. */ children: ReactNode[]; /** Keeps it on the page as called wrong or not; null no longer. */ keep: (wrong: boolean | null, begins?: boolean) => void }) {
  const roomName = useRoomName(), asks = useAsks();
  const [open, setOpen] = useState(false);
  const [forgetting, setForgetting] = useState<boolean | null>(null);
  const { act, busy, failure } = useActHere(), said = useId();
  const client = useQueryClient(), slip = useRef<HTMLLIElement>(null), last = useRef<HTMLButtonElement>(null);
  /** What got no answer may have been carried out. */
  const unheard = useRef(new Set<string>());
  const tell = async (kind: "dispute" | "forget") => {
    let answer = "unavailable";
    // Nora may hide it before her answer is here.
    keep(wrong, true);
    const done = await act(async (person) => {
      const told = await withProof(() => submit("/v1/intake/operations", person, { kind, unit: claim.unit, subject: claim.id }));
      answer = told.outcome;
      return told;
    });
    if (answer === "unavailable") unheard.current.add(kind);
    else if (answer === "complete" || answer === "rejected") unheard.current.delete(kind);
    if (done) {
      const slips = [...document.querySelectorAll(".slip")].filter((s) => s === slip.current || !s.parentElement!.closest(".why[inert]") && !slip.current!.contains(s)), at = slips.indexOf(slip.current!);
      const next = kind === "dispute" ? last.current : (slips[at + 1] ?? slips[at - 1])?.querySelector<HTMLElement>("[aria-expanded]") ?? document.querySelector<HTMLElement>("main button");
      // Nora said that she hides it, so it is not shown again either where she cannot be read right after.
      client.setQueryData(q.claims(claim.unit).queryKey, without(claim.id));
      flushSync(() => keep(kind === "dispute" ? true : null));
      settle(next);
      if (kind === "forget" && talk.about.get()?.id === claim.id) talk.about.set(null);
      // What rests on it may not stay on another page either.
      for (const key of ["graph", "thread"]) void client.resetQueries({ queryKey: [key] });
    } else keep(wrong || unheard.current.size ? wrong : null);
    await client.invalidateQueries({ queryKey: ["claims"] });
  };
  return (
    <li className="slip" data-open={open} ref={slip}>
      <button className="glance" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={wrong ? "belief gone" : "belief"} id={said}>{glance}</span>
        {when && <span className="spanned small soft">{when}</span>}
        <ChevronDown className="i turn" aria-hidden="true" />
      </button>
      <div role="status">{wrong && <p className="small soft swap">{t("you.disputed")}</p>}</div>
      {!wrong && claim.state === "disputed" && <p className="small soft">{t("you.questioned")}</p>}
      {failure}
      <div className="why" data-open={open} inert={!open}>
        <div>
          {beyond(claim, glance).map((said, i) => <p key={i} className={i ? "noted small soft" : "noted"}>{said}</p>)}
          {children.length > 0 && <ul className="slips inside">{children}</ul>}
          <p className="small soft">{sure(claim)}</p>
          <p className="whence small soft">
            {claim.room ? <UsersRound className="i" aria-hidden="true" /> : <Lock className="i" aria-hidden="true" />}
            <span>{claim.room ? roomName(claim.room) : t("you.privately")}</span>
            <span className="ago">{age(claim.asserted_at)}</span>
          </p>
          {claim.sources.length > 0 && <div className="from-where">
            <h4>{t("seen.title")}</h4>
            <Evidence seen={claim.sources.map((s, i) => ({ id: String(i), as: "said", by: s.sent_by ?? null, text: s.text, sent: s.attached, at: s.sent_at }))} />
          </div>}
          {forgetting && <p className="forgets small soft">{t("you.forgetNote")}</p>}
          <div className="r">
            {claim.text && asks(claim) && <Button variant="outline" size="sm" aria-describedby={said} onClick={() => askAbout({ kind: "row", id: claim.id, label: called(claim)! })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("you.askWhy")}
            </Button>}
            <span className="sp" />
            {!wrong && !forgetting && <Button variant="ghost" size="sm" aria-describedby={said} disabled={busy} onClick={() => void tell("dispute")}>{t("you.wrong")}</Button>}
            {forgetting ? (
              <>
                <Button variant="ghost" size="sm" aria-describedby={said} autoFocus onClick={() => setForgetting(false)}>{t("you.keep")}</Button>
                <Button variant="destructive" size="sm" data-tone="bad" aria-describedby={said} disabled={busy} onClick={() => void tell("forget")}>{t("you.forgetConfirm")}</Button>
              </>
            ) : (
              <Button variant="ghost" size="sm" aria-describedby={said} ref={last} autoFocus={forgetting === false} onClick={() => setForgetting(true)}>{t("you.forget")}</Button>
            )}
          </div>
        </div>
      </div>
    </li>
  );
}
