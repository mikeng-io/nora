import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowRight, CircleDashed, CirclePause, MessageCircle } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button, buttonVariants } from "@portal/ui/button";
import { isHere, type Place } from "../api/managed";
import { panel, STEPS, type Connection, type Step } from "../api/panel";
import { toTalk } from "../conversation/state";
import { settle } from "../you/keyboard";
import { AddGroup } from "./AddRoom";
import { useChange } from "./change";
import { Connect } from "./Connection";
import { useConnections, type Asking as Told } from "./connected";
import { nameOfWay, whereKeys } from "./Connections";
import type { PageName } from "./names";
import { OwnAccount } from "./OwnAccount";
import { onIt } from "./pages";
import { Choice, Head, Is, Stands } from "./parts";
import { changes, whyNot } from "./registry";
import { InRoom } from "./Room";
import { SettingRow } from "./Setting";
import { ifTheirs } from "./steady";
import { p, pn } from "./words";

const addressOf = (id: Step["id"]) => `/panel/set-up/${id}`;
/** How often it is looked whether one is done that is done elsewhere: in a chat, or by Nora. */
const LOOKS_MS = 5_000;
/** Where each is changed once it is done. */
const PAGE: Partial<Record<Step["id"], [to: string, name: () => string]>> = { model: ["/panel/behaviour", () => p("page.behaviour")], group: ["/panel/rooms", () => p("page.rooms")], account: ["/panel/connections", () => p("page.connections")], room: ["/panel/rooms", () => p("page.rooms")] };

/** The steps from nothing to her first answer, each done right here. The first that is left is open, so whoever comes back goes on where it was left; `item` opens another. */
export function SetUp({ steps, item, told, pages, places }: { steps: Step[]; item?: string | undefined; told: Told; pages: PageName[]; places: Place[] }) {
  const all = STEPS.flatMap((id) => steps.filter((s) => s.id === id)), left = all.filter((s) => s.state === "open").length;
  const head = useRef<HTMLAnchorElement>(null);
  /** The one that was open last, and the one before it that was then done or put aside: that is said, and the next one is there with the keyboard on it. `from`: its address, where the page is still at that, for it opens the next one from then on. */
  const [last, setLast] = useState<Step>(), [over, setOver] = useState<{ step: Step; from: string | undefined } | null>(null);
  const was = all.find((s) => s.id === last?.id), passed = last?.state === "open" && was && was.state !== "open" ? was : null, from = passed ? (passed.id === item ? item : undefined) : over?.from;
  const open = all.find((s) => s.id === item && s.id !== from && s.state !== "done") ?? all.find((s) => s.state === "open");
  if (open?.id !== last?.id || open?.state !== last?.state) { setLast(open); if (passed) setOver({ step: passed, from }); else if (open?.id !== last?.id) setOver(null); }
  const gone = over?.step;
  useQuery({ ...panel.steps, refetchInterval: open ? LOOKS_MS : false });
  useEffect(() => { if (gone) settle(head.current); }, [gone]);
  return (
    <>
      <Head title={p("page.set-up")} lede={p("lede.set-up")} />
      <p className="cp-left" role="status">{gone && <>{p(gone.state === "done" ? "step.over" : "step.waits", { step: p(`step.${gone.id}`) })} </>}{left ? pn("step.left", left) : p(all.every((s) => s.state === "done") ? "step.allDone" : "step.onlyAside")}</p>
      <ol className="cp-steps">
        {all.map(({ id, state }) => {
          const on = id === open?.id, page = PAGE[id];
          return (
            <li key={id} data-state={state} data-open={on || undefined} aria-current={on ? "step" : undefined}>
              <div className="cp-step">
                <span>
                  {state === "done" ? <b>{p(`step.${id}`)}</b> : <Link ref={on ? head : undefined} to={addressOf(id) as never} replace={on} onClick={() => setOver(null)} className="cp-over">{p(`step.${id}`)}</Link>}
                  {state !== "done" && <span className="small soft">{p(`step.${id}.note`)}</span>}
                </span>
                {state === "done" && page && pages.includes(page[0].slice("/panel/".length) as PageName) && <Link to={page[0] as never} className="cp-go">{page[1]()}<ArrowRight className="i" aria-hidden="true" /></Link>}
                {state === "done" ? <Is mood="ok">{p("step.done")}</Is> : state === "open" ? <Is mood="soft" mark={CircleDashed}>{p("step.open")}</Is> : <Is mood="soft" mark={CirclePause}>{p("step.aside")}</Is>}
              </div>
              {on && <Doing key={state} step={open} told={told} places={places} account={all.find((s) => s.id === "account")?.state === "done"} />}
            </li>
          );
        })}
      </ol>
      {!left && <p><Link to={"/panel" as never} data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}>{p("page.overview")}<ArrowRight className="i" aria-hidden="true" /></Link></p>}
    </>
  );
}

/** What one step takes, for whoever may do it, and that it can wait. */
function Doing({ step: { id, state }, told, places, account }: { step: Step; told: Told; places: Place[]; account: boolean }) {
  const { ask, busy, says } = useChange(), box = useRef<HTMLDivElement>(null), top = places.find((x) => x.kind === "instance"), units = places.filter((x) => x.kind === "unit" && isHere(x)), rooms = units.filter(changes);
  const keys = onIt(places, "manage_credentials"), wait = (kind: "put_aside_step" | "take_up_step") => void ask({ kind, subject: id });
  if (state === "aside") return <div className="cp-doing" ref={box}><p className="soft">{p("step.asideNote")}</p>{says}<div><Button variant="outline" disabled={busy} onClick={() => wait("take_up_step")}>{p("step.takeUp")}</Button></div></div>;
  const does: Record<Step["id"], () => ReactNode> = {
    passkey: () => <ToYou />,
    model: () => (keys && onIt(places, "manage_settings") ? <Model told={told} /> : null),
    group: () => (changes(top) ? <AddGroup first={!units.length} onMade={() => {}} /> : top ? <p className="soft">{whyNot(top)}</p> : null),
    account: () => (keys ? <Account told={told} /> : null),
    own_account: () => (account ? <OwnAccount /> : <p className="note"><span>{p("own.noAccount")} <Link className="cp-go" to={addressOf("account") as never}>{p("own.toAccount")}<ArrowRight className="i" aria-hidden="true" /></Link></span></p>),
    room: () => (rooms[0] ? <Inside unit={rooms.find((u) => u.primary) ?? rooms[0]} /> : units[0] ? <p className="soft">{whyNot(units[0])}</p> : <p className="note"><span>{p("step.room.noGroup")} <Link className="cp-go" to={addressOf("group") as never}>{p("step.room.toGroup")}<ArrowRight className="i" aria-hidden="true" /></Link></span></p>),
    answer: () => <Answer told={told} may={onIt(places, "manage_settings")} />,
  };
  const work = does[id]();
  return (
    <div className="cp-doing" ref={box}>
      {work ?? <p className="soft">{p("step.others")}</p>}
      {says}
      {work && <div className="cp-wait"><Button variant="ghost" size="sm" disabled={busy} onClick={() => wait("put_aside_step")}>{p("step.putAside")}</Button><span className="small soft">{p("step.canWait")}</span></div>}
    </div>
  );
}

const ToYou = () => <p><Link to="/you" search={{ view: "control" }} data-slot="button" className={cn(buttonVariants())}>{p("step.toYou")}<ArrowRight className="i" aria-hidden="true" /></Link></p>;

/** Which of several services, where there is a choice, and then what that one takes. */
function One({ all, every, everything, label }: { all: Connection[]; every: Connection[]; everything: boolean; label: string }) {
  const [id, setId] = useState<string | null>(null), way = all.find((c) => c.id === id) ?? all.find((c) => c.trying) ?? all.find((c) => c.credential) ?? all[0];
  if (!way) return <p className="soft">{p("con.doneAtHost")}</p>;
  return (
    <>
      {all.length > 1 && <Choice label={label} named value={way.id} onChoose={setId} items={all.map((c) => ({ value: c.id, label: nameOfWay(c) }))} />}
      <Connect key={way.id} way={way} all={every} everything={everything} />
    </>
  );
}

/** A key first, and then the provider and the model that she is to think with. */
function Model({ told }: { told: Told }) {
  const ways = useConnections(told), { items } = ways, models = items.filter((c) => c.kind === "models"), ready = models.filter((c) => c.credential), [more, setMore] = useState(false);
  const all = useQuery(panel.settings).data?.payload?.items ?? [], sets = all.filter((s) => s.id === "llm.provider" || s.id === "llm.model");
  const keyOf = (name: string) => { const way = models.find((c) => c.id === `models.${name}`); return way && !way.credential ? { how: "none" as const, at: null } : undefined; };
  return (
    <>
      {!!ready.length && <ul className="cp-sets">{ready.map((c) => <li key={c.id} className="cp-have"><b>{nameOfWay(c)}</b><Stands state={c.state} /></li>)}</ul>}
      {(!ready.length || more) && <One all={models.filter((c) => !c.credential)} every={items} everything={told.everything} label={p("step.model.provider")} />}
      {!!ready.length && !more && models.length > ready.length && <div className="cp-another"><Button variant="link" size="sm" onClick={() => setMore(true)}>{p("step.model.another")}</Button></div>}
      {!!ready.length && <><h3>{p("step.model.which")}</h3><ul className="cp-sets">{sets.map((s) => <SettingRow key={s.id} setting={s} all={all} sought={false} keyAt={whereKeys(ways, true)} {...(s.id === "llm.provider" && { keyOf })} />)}</ul></>}
    </>
  );
}

function Account({ told }: { told: Told }) {
  const { items } = useConnections(told);
  return <One all={items.filter((c) => c.kind === "chat" && c.way !== "host")} every={items} everything={told.everything} label={p("step.account.which")} />;
}

/** Said from inside, so that nobody has to look for the id of a group. */
const Inside = ({ unit }: { unit: Place }) => (
  <>
    <ol className="cp-how-to">
      <li>{p("step.room.1")}</li>
      {unit.words_inside && <li>{p("step.room.2")}<InRoom unit={unit} /></li>}
    </ol>
    <p className="small soft">{p(unit.words_inside ? "step.room.3" : "step.room.next")} <Link className="cp-go" to={"/panel/rooms/new" as never}>{p("step.room.byId")}<ArrowRight className="i" aria-hidden="true" /></Link></p>
  </>
);

/** Written to her here or in any chat. A model that is read at a start alone is no use before that. */
function Answer({ told: { setup }, may }: { told: Told; may: boolean }) {
  const read = ifTheirs(may, useQuery({ ...panel.settings, refetchOnMount: false, enabled: may })).data?.payload?.items ?? [], since = setup && Date.parse(setup.started_at ?? "");
  const later = !!since && read.some((s) => (s.id === "llm.provider" || s.id === "llm.model") && s.applies === "next_start" && !!s.changed_at && Date.parse(s.changed_at) > since);
  return (
    <>
      {later && <p className="note"><span>{p("step.answer.later")}</span></p>}
      <p>{p("step.answer.how")}</p>
      <div><Button onClick={toTalk}><MessageCircle aria-hidden="true" />{p("step.answer.go")}</Button></div>
    </>
  );
}
