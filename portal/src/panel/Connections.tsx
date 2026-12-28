import { Link } from "@tanstack/react-router";
import { ArrowRight, AtSign, BrainCircuit, Cable, Map as MapIcon, MapPin, Search, type LucideIcon } from "lucide-react";
import { Button } from "@portal/ui/button";
import type { ReactNode } from "react";
import type { Connection } from "../api/panel";
import { Brand } from "../gate/Brand";
import { nameOf, platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { meaning, sentences } from "../status/words";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { answers, halted, useConnections } from "./connected";
import { Line, Lines, Wants } from "./Line";
import { byNeed, Head, needs, Stands, well } from "./parts";
import { Finds, MANY, named, Over, SortBy, sorted, useSorts, type By } from "./sort";
import { useView } from "./view";
import { p, pn, type Word } from "./words";

/** What she uses one for, by the page's own words. A chat platform has its own mark in place of one of these. */
const FOR: Record<Connection["kind"], [Word, LucideIcon]> = { chat: ["con.for.chat", Cable], models: ["ways.models", BrainCircuit], search: ["ways.search", Search], maps: ["ways.maps", MapIcon], positions: ["ways.positions", MapPin], posts: ["con.for.posts", AtSign] };
/** What a service is called, by its id and by what Nora says. The provider of models without a name in her settings has none that a page could show, and one that her settings don't have any more is called as they called it. */
export const nameOfService = (id: string, said: string | null) => (id === "models" ? p("con.modelProvider") : (said ?? platformName(id.replace(/^models\./, ""))));
export const nameOfWay = ({ id, kind, name }: Pick<Connection, "id" | "kind" | "name">) => nameOfService(id, kind === "chat" ? null : name);
export const purposeOf = ({ kind }: Pick<Connection, "kind">) => p(FOR[kind][0]);
/** Where one is by itself. */
export const addressOfWay = (id: string) => `/panel/connections/${id}`;
/** Where she is given a key that she lacks: at an address here, on her own machine, or by whoever manages her accounts and keys. Null where that can't be told. */
export type KeyAt = { to: string } | "host" | "others" | null;
/** That, of one service or, with null, of whichever it is: only a connection that was read has a page. `may`: whether they are theirs to see. */
export const whereKeys = ({ items, data, unserved, others }: ReturnType<typeof useConnections>, may: boolean) => (id: string | null): KeyAt =>
  !may || others ? "others" : unserved ? "host" : !data ? null : !items.some((c) => (id === null || c.id === id) && takes(c)) ? "host" : { to: id === null ? "/panel/connections" : addressOfWay(id) };

/** Whether an account or a key is given at its own page: where Nora offers that, while something is being tried there, and for the phone that she had before, which has a route of its own. */
const takes = ({ id, state, offers, being_tried: tried }: Connection) => tried || offers.some((o) => o === "connect" || o === "replace") || (id === "whatsapp" && state !== "not_set_up");
/** What is wrong with one that needs somebody or is down. Of what she can't answer without, and of what is down, it is said in the words of Status, and that a key is missing or paused is said beside it. */
export function whyOut(way: Connection): string | undefined {
  const { kind, state, reason, health_part: id } = way;
  if (id && (state === "not_working" || (answers(way) && (needs(state) || halted(way))))) return sentences([meaning({ id, state: "unavailable", reason }), halted(way) && p("con.halted")]);
  return needs(state) ? p(state === "waiting" ? "con.waits" : state === "no_key" ? "con.noKey" : kind === "chat" ? "ways.out" : "ways.refused") : undefined;
}
/** That it has yet to show whether her model's key works, which is no fault: one that was given here was tried then. */
export const yetOf = ({ credential }: Connection): Word => (credential?.since ? "con.yetGiven" : "con.yet");
/** That it is mended on her own machine, where that is so. */
export const atHost = (way: Connection) => needs(way.state) && !takes(way) && p(way.state === "no_key" ? "set.keyAtHost" : "con.againAtHost");

/** Its own mark, or what stands for what it is for. */
export function MarkOf({ id, kind }: Pick<Connection, "id" | "kind">) { const Icon = FOR[kind][1]; return kind === "chat" ? <Brand of={id} /> : <Icon className="i" aria-hidden="true" />; }

/** Since when there is a credential and who gave it, or how it is linked without one. */
export function givenAs({ credential, state, way, at_host: atHost }: Connection): string | null {
  // A phone that is linked is known to her bridge alone, which Nora tells as kept at the host too.
  if (way === "scan") return state === "not_set_up" ? null : p("ways.byPhone");
  if (atHost) return p("con.atHost");
  if (credential?.since) return credential.by ? p("ways.keyed", { when: clock(credential.since), name: nameOf(credential.by) }) : p("ways.keyedOnly", { when: clock(credential.since) });
  return null;
}

/** Every account and provider she uses, and how each stands. Each leads to where it is changed. */
export function Connections({ told }: { told: Parameters<typeof useConnections>[0] }) {
  const read = useConnections(told), [{ find = "" }, show] = useView(), found = find.trim() ? read.items.filter((c) => named(find, nameOfWay(c), purposeOf(c))) : read.items, here = byNeed(found.filter((c) => c.state !== "not_set_up")), rest = found.filter((c) => c.state === "not_set_up");
  const columns: By[] = [{ by: "name", name: p("ways.service") }, { by: "since", name: p("ways.since"), down: true }, { by: "wrote", name: p("ways.wrote"), down: true }, { by: "state", name: p("ways.state") }], sorts = useSorts(columns), phone = onPhone.use(), over = (by: string) => <Over of={columns.find((c) => c.by === by)!} sorts={sorts} />;
  const inOrder = (all: Connection[]) => sorted(all, sorts.sort, (c, by) => (by === "name" ? nameOfWay(c) : by === "since" ? c.since && Date.parse(c.since) : by === "wrote" ? c.last_written_at && Date.parse(c.last_written_at) : p(`state.${c.state}`))), says = find.trim() && pn("con.found", found.length), clear = <div className="cp-empty"><p>{p("con.foundNone")}</p><Button variant="outline" onClick={() => show({ find: undefined })}>{p("find.clear")}</Button></div>;
  // Those that need somebody stand first by themselves, unless another order was asked for.
  const off = phone && !sorts.sort ? here.filter((c) => !well(c.state)) : [], ofKind = (chat: boolean) => here.filter((c) => (c.kind === "chat") === chat && !off.includes(c));
  return (
    <>
      <Head title={p("page.connections")} lede={p("lede.connections")} />
      <Held read={read} what={p("read.connections")} many={6}>{() => phone ? (
        <>
          {read.items.length > MANY && <Finds label={p("con.find")} value={find} onFind={(to) => show({ find: to || undefined })} says={says}><SortBy of={columns} sorts={sorts} /></Finds>}
          {!found.length && clear}
          {([[pn("bar.look", off.length), off], [p("ways.chat"), ofKind(true)], [p("ways.provider"), ofKind(false)], [p("con.rest"), rest]] as const).map(([title, all]) => all.length > 0 && <Lines key={title} title={title}>{inOrder(all).map((way) => <li key={way.id}><OneWay way={way} others={read.others} /></li>)}</Lines>)}
        </>
      ) : (
        <>
          {read.items.length > MANY && <Finds label={p("con.find")} value={find} onFind={(to) => show({ find: to || undefined })} says={says}><SortBy of={columns} sorts={sorts} /></Finds>}
          {here.length > 1 && read.items.length <= MANY && <SortBy of={columns} sorts={sorts} />}
          {!found.length && clear}
          {([["chat", here.filter((c) => c.kind === "chat")], ["provider", here.filter((c) => c.kind !== "chat")]] as const).map(([kind, all]) => all.length > 0 && (
            <section className="blk" key={kind}>
              <h2>{p(`ways.${kind}`)}</h2>
              <ul className="cp-ways" data-kind={kind} data-short={read.short || undefined}>
                <li className="cp-named"><span>{over("name")}</span>{!read.short && <><span aria-hidden="true">{p("ways.account")}</span><span aria-hidden="true">{p("ways.key")}</span></>}<span>{over("since")}</span>{kind === "chat" && <span>{over("wrote")}</span>}<span>{over("state")}</span></li>
                {inOrder(all).map((way) => <Way key={way.id} way={way} short={read.short} others={read.others} />)}
              </ul>
            </section>
          ))}
          {rest.length > 0 && (
            <section className="blk">
              <h2>{p("con.rest")}</h2>
              <ul className="cp-rest">{rest.map((way) => (
                <li key={way.id}>
                  <span className="tile"><MarkOf {...way} /></span>
                  <span><Link to={addressOfWay(way.id) as never} className="cp-over">{nameOfWay(way)}</Link><span className="small soft">{purposeOf(way)}</span></span>
                  <span className="cp-go" aria-hidden="true">{p(way.offers.includes("connect") ? "con.connect" : "con.look")}<ArrowRight className="i" /></span>
                </li>
              ))}</ul>
            </section>
          )}
        </>
      )}</Held>
      <ReadNotice error={read.unserved} what={p("read.connections")} />
      <p className="infile small soft">{sentences([...(read.others && read.short ? [p("ways.others")] : []), p("ways.private"), p("ways.kept")])}</p>
    </>
  );
}

/** What is wrong with one, or what it still waits for. */
const whyNot = (way: Connection) => whyOut(way) ?? (way.state === "yet" && p(yetOf(way)));
/** The same as a row on a phone: how it stands, and of one that is not as it should be why. Its account, its key and since when stand at its own page. */
function OneWay({ way, others }: { way: Connection; others: boolean }) {
  const { id, kind, state, last_written_at: last } = way, why = whyNot(way), named = { to: addressOfWay(id), media: <MarkOf {...way} />, name: nameOfWay(way) }, stands = <Stands state={state} />;
  if (why) return <Line {...named} says={<Wants is={stands}>{sentences([why, !others && atHost(way)])}</Wants>} />;
  return <Line {...named} says={kind === "chat" && last ? <><span className="sr">{p("ways.wrote")}: </span>{age(last)}</> : purposeOf(way)} value={state !== "not_set_up" ? stands : way.offers.includes("connect") && <span className="cp-go">{p("con.connect")}</span>} />;
}

/** `short`: neither accounts nor keys are told. `others`: they are somebody else's to look after. */
function Way({ way, short, others }: { way: Connection; short: boolean; others: boolean }) {
  const { id, kind, account, state, since, last_written_at: last } = way, why = whyNot(way);
  return (
    <li className="cp-way" data-state={state}>
      <span className="cp-who"><span className="tile"><MarkOf {...way} /></span><span><Link to={addressOfWay(id) as never} className="cp-over">{nameOfWay(way)}</Link>{kind !== "chat" && <span className="small soft">{purposeOf(way)}</span>}</span></span>
      {!short && <Told name={p("ways.account")}>{account}</Told>}
      {!short && <Told soft name={p("ways.key")}>{givenAs(way)}</Told>}
      <Told soft name={p("ways.since")}>{since && clock(since)}</Told>
      {kind === "chat" && <Told soft name={p("ways.wrote")}>{last && age(last)}</Told>}
      <span className="cp-is"><Stands state={state} /></span>
      {why && <p className="cp-do small">{sentences([why, !others && atHost(way)])}{((needs(state) && takes(way)) || halted(way)) && <> <span className="cp-go" aria-hidden="true">{p(state === "waiting" || way.being_tried || halted(way) ? "con.look" : state === "no_key" ? "con.giveKey" : way.way === "paste" && way.asks[0] !== "token" ? "con.do.replace.key" : "con.again")}<ArrowRight className="i" /></span></>}</p>}
    </li>
  );
}

/** One value under its name. Where there is a head over the column the name is for whoever hears the row; what is not known keeps its place alone. */
const Told = ({ name, soft, children }: { name: string; soft?: boolean; children: ReactNode }) => <span data-void={!children || undefined} className={soft ? "cp-told soft" : "cp-told"}>{children && <><span className="cp-name">{name} </span>{children}</>}</span>;
