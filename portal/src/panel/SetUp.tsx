import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowRight, CircleDashed, CirclePause, LoaderCircle, MessageCircle } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button, buttonVariants } from "@portal/ui/button";
import { isHere, type Place } from "../api/managed";
import { panel, type Connection, type Setting, type Step } from "../api/panel";
import { toTalk } from "../conversation/state";
import { listed } from "../i18n";
import { sentences } from "../status/words";
import { settle } from "../you/keyboard";
import { AddGroup } from "./AddRoom";
import { useChange } from "./change";
import { Connect } from "./Connection";
import { useConnections, type Asking as Told } from "./connected";
import { nameOfWay, whereKeys } from "./Connections";
import { PanelLink, panelLink } from "./link";
import type { PageName } from "./names";
import { NoneYet } from "./FirstAccount";
import { Brought, OwnAccount } from "./OwnAccount";
import { addressOfStep, onIt } from "./pages";
import { Choice, Head, Is, Stands } from "./parts";
import { changes, whyNot } from "./registry";
import { InRoom } from "./Room";
import { SettingRow } from "./Setting";
import { ifTheirs } from "./steady";
import { p, pn } from "./words";

/** How often it is looked whether one is done that is done elsewhere: in a chat, or by Nora. */
const LOOKS_MS = 5_000;
/** What somebody must hold on the whole of her to say of a step that it can wait. Of the others whoever manages anything says it. */
const TAKES: Partial<Record<Step["id"], Place["actions"][number]>> = { model: "manage_settings", second_model: "manage_settings", account: "manage_credentials", group: "delegate", room: "delegate" };
/** What a step is for, and what isn't possible while it is left. That she doesn't know somebody yet is all there is to say of their own account. */
export const aboutStep = ({ id, keeps }: Step) => { const rest = keeps.filter((what) => what !== "being_known_in_chats"); return sentences([p(`step.${id}.note`), rest.length > 0 && p("step.keeps", { what: listed(rest.map((what) => p(`keeps.${what}`))) })]); };
/** Where each is changed once it is done. */
const PAGE: Partial<Record<Step["id"], [to: string, name: () => string]>> = { model: ["/panel/behaviour", () => p("page.behaviour")], group: ["/panel/rooms", () => p("page.rooms")], account: ["/panel/connections", () => p("page.connections")], room: ["/panel/rooms", () => p("page.rooms")] };

/** The steps from nothing to her first answer, each done right here. The first that is left is open, so whoever comes back goes on where it was left; `item` opens another. */
export function SetUp({ steps: all, item: named, told, pages, places }: { steps: Step[]; item?: string | undefined; told: Told; pages: PageName[]; places: Place[] }) {
  const item = named?.replace("-", "_");
  const client = useQueryClient(), left = all.filter((s) => s.state === "open").length;
  const head = useRef<HTMLAnchorElement>(null);
  /** The one that was open last, and the one before it that was then done or put aside: that is said, and the next one is there with the keyboard on it. `from`: its address, where the page is still at that, for it opens the next one from then on. */
  const [last, setLast] = useState<Step>(), [over, setOver] = useState<{ step: Step; from: string | undefined } | null>(null);
  const was = all.find((s) => s.id === last?.id), passed = last?.state === "open" && was && was.state !== "open" ? was : null, from = passed ? (passed.id === item ? item : undefined) : over?.from;
  const open = all.find((s) => s.id === item && s.id !== from && s.state !== "done") ?? all.find((s) => s.state === "open");
  if (open?.id !== last?.id || open?.state !== last?.state) { setLast(open); if (passed) setOver({ step: passed, from }); else if (open?.id !== last?.id) setOver(null); }
  const gone = over?.step;
  const { data: read, dataUpdatedAt: at, isError: away } = useQuery({ ...panel.steps, refetchInterval: open ? LOOKS_MS : false });
  // With a step more or less stands differently than it was read: her rooms, or what she started with.
  useEffect(() => { if (gone) { settle(head.current); void client.invalidateQueries({ queryKey: ["managed"] }); } }, [client, gone]);
  return (
    <>
      <Head title={p("page.set-up")} lede={p("lede.set-up")} />
      <p className="cp-left" role="status">{gone && <>{p(gone.state === "done" ? "step.over" : "step.waits", { step: p(`step.${gone.id}`) })} </>}{left ? pn("step.left", left) : p(all.every((s) => s.state === "done") ? "step.allDone" : "step.onlyAside")}</p>
      <Brought keys={!left} />
      <ol className="cp-steps">
        {all.map((one) => {
          const { id, state } = one, on = id === open?.id, page = PAGE[id];
          return (
            <li key={id} data-state={state} data-open={on || undefined} aria-current={on ? "step" : undefined}>
              <div className="cp-step">
                <span>
                  {state === "done" ? <b>{p(`step.${id}`)}</b> : <PanelLink ref={on ? head : undefined} to={addressOfStep(id)} replace={on} onClick={() => setOver(null)} className="cp-over">{p(`step.${id}`)}</PanelLink>}
                  {state !== "done" && <span className="small soft">{aboutStep(one)}</span>}
                </span>
                {state === "done" && page && pages.includes(page[0].slice("/panel/".length) as PageName) && <PanelLink to={page[0]} className="cp-go">{page[1]()}<ArrowRight className="i" aria-hidden="true" /></PanelLink>}
                {state === "done" ? <Is mood="ok">{p("step.done")}</Is> : state === "open" ? <Is mood="soft" mark={CircleDashed}>{p("step.open")}</Is> : <Is mood="soft" mark={CirclePause}>{p("step.aside")}</Is>}
              </div>
              {on && <Doing key={state} step={open} heard={{ when: read?.when, at, away }} told={told} places={places} account={all.find((s) => s.id === "account")?.state === "done"} />}
            </li>
          );
        })}
      </ol>
      {!left && <p className="cp-onward"><PanelLink to={panelLink("overview")} data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}>{p("page.overview")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></p>}
    </>
  );
}

/** What one step takes, for whoever may do it, and that it can wait. */
/** When Nora last said how the steps stand: by her own clock, and by that of whoever looks. `away`: whether she can't be asked since. */
type Heard = { when: string | undefined; at: number; away: boolean };
function Doing({ step: { id, state, at_host: atHost }, heard, told, places, account }: { step: Step; heard: Heard; told: Told; places: Place[]; account: boolean }) {
  const { ask, busy, says } = useChange(), box = useRef<HTMLDivElement>(null), top = places.find((x) => x.kind === "instance"), units = places.filter((x) => x.kind === "unit" && isHere(x)), rooms = units.filter(changes);
  const keys = onIt(places, "manage_credentials"), may = onIt(places, TAKES[id]), wait = (kind: "put_aside_step" | "take_up_step") => void ask({ kind, subject: id });
  if (state === "aside") return <div className="cp-doing" ref={box}><p className="soft">{p("step.asideNote")}</p>{says}{may && <div><Button variant="outline" disabled={busy} onClick={() => wait("take_up_step")}>{p("step.takeUp")}</Button></div>}</div>;
  const does: Record<Step["id"], () => ReactNode> = {
    passkey: () => <ToYou />,
    model: () => (keys && onIt(places, "manage_settings") ? <Model told={told} heard={heard} /> : null),
    second_model: () => (keys && may ? <Model second told={told} heard={heard} /> : null),
    group: () => (changes(top) ? <AddGroup first={!units.length} onMade={() => {}} /> : top ? <p className="soft">{whyNot(top)}</p> : null),
    account: () => (keys ? <Account told={told} /> : null),
    own_account: () => (account ? <OwnAccount may={keys} /> : <NoneYet may={keys} />),
    room: () => (rooms[0] ? <Inside unit={rooms.find((u) => u.primary) ?? rooms[0]} /> : units[0] ? <p className="soft">{whyNot(units[0])}</p> : <p className="note"><span>{p("step.room.noGroup")} <PanelLink className="cp-go" to={addressOfStep("group")}>{p("step.room.toGroup")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></span></p>),
    answer: () => <Answer told={told} may={onIt(places, "manage_settings")} />,
  };
  const work = atHost ? <p className="soft">{p("step.atHost")}</p> : does[id]();
  return (
    <div className="cp-doing" ref={box}>
      {work ?? <p className="soft">{p("step.others")}</p>}
      {says}
      {work && may && <div className="cp-wait"><Button variant="ghost" size="sm" disabled={busy} onClick={() => wait("put_aside_step")}>{p("step.putAside")}</Button><span className="small soft">{p("step.canWait")}</span></div>}
    </div>
  );
}

const ToYou = () => <p><Link to="/you" search={{ view: "control" }} data-slot="button" className={cn(buttonVariants())}>{p("step.toYou")}<ArrowRight className="i" aria-hidden="true" /></Link></p>;

/** Which of several services, where there is a choice, and then what that one takes. */
function One({ all, every, everything, label }: { all: Connection[]; every: Connection[]; everything: boolean; label: string }) {
  const [id, setId] = useState<string | null>(null), way = all.find((c) => c.id === id) ?? all.find((c) => c.being_tried) ?? all.find((c) => c.credential) ?? all[0];
  if (!way) return <p className="soft">{p("con.doneAtHost")}</p>;
  return (
    <>
      {all.length > 1 && <Choice label={label} named value={way.id} onChoose={setId} items={all.map((c) => ({ value: c.id, label: nameOfWay(c) }))} />}
      <Connect key={way.id} way={way} all={every} everything={everything} />
    </>
  );
}

const MAIN = ["llm.provider", "media.describe.image.model", "llm.model"], SECOND = ["model_routes.lesson_check.provider", "model_routes.lesson_check.model"];
/** A key first, and then the provider and the model that she is to think with. `second`: those of the one that checks what she learns. */
function Model({ told, heard, second = false }: { told: Told; heard: Heard; second?: boolean }) {
  const ways = useConnections(told), { items } = ways, models = items.filter((c) => c.kind === "models"), ready = models.filter((c) => c.credential), [more, setMore] = useState(false);
  const all = useQuery(panel.settings).data?.payload?.items ?? [], [blind, setBlind] = useState(false), eyes = all.find((s) => s.id === MAIN[1]);
  // She takes no main model while she is to look at pictures and has nothing to do it with, so that is asked for before it.
  if (!blind && eyes && !eyes.value) setBlind(true);
  const sets = (second ? SECOND : MAIN).flatMap((id) => all.filter((s) => s.id === id && (s !== eyes || blind))), both = sets.filter((s) => s !== eyes);
  const keyOf = (name: string) => { const way = models.find((c) => c.id === `models.${name}`); return way && !way.credential ? { how: "none" as const, at: null } : undefined; }, provider = both[0]?.value;
  // Both count at once while she runs without a model, so with both of them she is on her way.
  const starts = !second && both.length === 2 && both.every((s) => s.applies === "at_once" && s.value) && !keyOf(String(provider));
  if (second && sets.some((s) => s.at_host)) return <p className="soft">{p("step.atHost")}</p>;
  return (
    <>
      {!!ready.length && <ul className="cp-sets">{ready.map((c) => <li key={c.id} className="cp-have"><b>{nameOfWay(c)}</b><Stands way={c} /></li>)}</ul>}
      {(!ready.length || more) && <One all={models.filter((c) => !c.credential)} every={items} everything={told.everything} label={p("step.model.provider")} />}
      {!!ready.length && !more && models.length > ready.length && <div className="cp-another"><Button variant="link" size="sm" onClick={() => setMore(true)}>{p("step.model.another")}</Button></div>}
      {!!ready.length && <><h3>{p(second ? "step.second_model.which" : "step.model.which")}</h3><ul className="cp-sets">{sets.map((s) => <SettingRow key={s.id} setting={s} all={all} sought={false} keyAt={whereKeys(ways, true)} {...(s === both[0] && { keyOf })} />)}</ul></>}
      {starts && <Starts sets={both} heard={heard} />}
      {second && <p className="small soft">{p("step.second_model.later")}</p>}
    </>
  );
}

/** How long she takes at most to start anew. */
const STARTS_MS = 120_000;
/** She has what she needs and is away for a moment. What was set is hers already, so the page has nothing to wait for but that she says so. */
function Starts({ sets, heard: { when, at, away } }: { sets: Setting[]; heard: Heard }) {
  // Up to when she last answered it is counted by Nora's own clock, and from then on by that of whoever looks, for the two may differ. Each read that fails draws this anew.
  const late = Date.parse(when ?? "") - Math.max(...sets.map((s) => Date.parse(s.changed_at ?? ""))) + (Date.now() - at) > STARTS_MS;
  if (away) return <p className={late ? "note bad" : "small soft"} role="status">{p(late ? "step.model.silent" : "step.model.away")}</p>;
  return late ? <p className="note bad" role="status">{p("step.model.late")}</p> : <p className="small cp-noted" role="status"><LoaderCircle className="i" aria-hidden="true" />{p("step.model.starts")}</p>;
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
    <p className="small soft">{p(unit.words_inside ? "step.room.3" : "step.room.next")} <PanelLink className="cp-go" to={panelLink("rooms", "new")}>{p("step.room.byId")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></p>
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
