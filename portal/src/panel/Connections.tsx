import { ArrowRight, AtSign, BrainCircuit, Cable, Map as MapIcon, MapPin, Search, type LucideIcon } from "lucide-react";
import type { Connection } from "../api/panel";
import { Brand } from "../gate/Brand";
import { nameOf, platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { meaning, sentences } from "../status/words";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { answers, halted, useConnections } from "./connected";
import { DataTable, type Column } from "./DataTable";
import { Wants } from "./Line";
import { byNeed, Head, needs, Stands, well } from "./parts";
import { MANY, named } from "./sort";
import { useView } from "./view";
import { p, pn, type Word } from "./words";

/** What she uses one for, by the page's own words. A chat platform has its own mark in place of one of these. */
const FOR: Record<Connection["kind"], [Word, LucideIcon]> = { chat: ["con.for.chat", Cable], models: ["ways.models", BrainCircuit], search: ["ways.search", Search], maps: ["ways.maps", MapIcon], positions: ["ways.positions", MapPin], posts: ["con.for.posts", AtSign] };
/** Services as they write their own names. A provider of models is named in her settings as their owner likes, and one that is not in this list stands as it is written there. */
const WRITTEN: Partial<Record<string, string>> = { anthropic: "Anthropic", deepseek: "DeepSeek", gemini: "Gemini", google: "Google", groq: "Groq", mistral: "Mistral", ollama: "Ollama", openai: "OpenAI", openrouter: "OpenRouter", xai: "xAI" };
/** What a service is called, by its id and by what Nora says. The provider of models without a name in her settings has none that a page could show, and one that her settings don't have any more is called as they called it. */
export const nameOfService = (id: string, said: string | null) => {
  if (id === "models") return p("con.modelProvider");
  const name = said ?? platformName(id.replace(/^models\./, ""));
  return Object.hasOwn(WRITTEN, name) ? WRITTEN[name]! : name;
};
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

/** Since when, said with what has been so since then: how long it has worked and how long it has been out are not the same thing. */
export const sinceAs = ({ state }: Pick<Connection, "state">) => (state === "connected" ? "works" : state === "needs_you" || state === "not_working" ? "out" : "other");

/** Every account and provider she uses, and how each stands. Each leads to where it is changed. */
export function Connections({ told }: { told: Parameters<typeof useConnections>[0] }) {
  const read = useConnections(told), [{ find = "" }, show] = useView(), found = find.trim() ? read.items.filter((c) => named(find, nameOfWay(c), purposeOf(c))) : read.items, phone = onPhone.use();
  const set = byNeed(found.filter((c) => c.state !== "not_set_up")), rest = found.filter((c) => c.state === "not_set_up");
  // On a phone those that need somebody stand first by themselves. Then where people reach her, what she works with, and what is not there.
  const off = phone ? set.filter((c) => !well(c.state)) : [], ofKind = (chat: boolean) => set.filter((c) => (c.kind === "chat") === chat && !off.includes(c));
  const group = (way: Connection) => (off.includes(way) ? { id: "look", name: pn("bar.look", off.length) } : way.state === "not_set_up" ? { id: "rest", name: p("con.rest") } : way.kind === "chat" ? { id: "chat", name: p("ways.chat") } : { id: "provider", name: p("ways.provider") });
  const columns: Column<Connection>[] = [
    { id: "name", name: p("ways.service"), names: true, cell: nameOfWay, by: nameOfWay },
    { id: "state", name: p("ways.state"), cell: (way) => <HowItStands way={way} others={read.others} />, by: ({ state }) => p(`state.${state}`) },
    { id: "since", name: p("ways.since"), cell: (way) => way.since && p(`con.since.${sinceAs(way)}`, { when: clock(way.since) }), by: ({ since }) => since && Date.parse(since), down: true },
    { id: "account", name: p("ways.account"), rare: true, cell: ({ account, bound }) => account ?? (bound ? p("con.bound") : null) },
    { id: "key", name: p("ways.key"), rare: true, wide: true, cell: givenAs },
    { id: "wrote", name: p("ways.wrote"), rare: true, wide: true, cell: ({ kind, last_written_at: last }) => kind === "chat" && last && age(last), by: ({ last_written_at: last }) => last && Date.parse(last), down: true },
  ];
  return (
    <>
      <Head title={p("page.connections")} lede={p("lede.connections")} />
      <Held read={read} what={p("read.connections")} many={6}>{() => (
        <div className="cp-connections">
          <DataTable label={p("page.connections")} columns={columns} rows={[...off, ...ofKind(true), ...ofKind(false), ...rest]} id={(way) => way.id} to={(way) => addressOfWay(way.id)} group={group}
            mark={(way) => <MarkOf {...way} />} says={(way) => way.kind !== "chat" && purposeOf(way)} short={(way) => inShort(way, read.others)}
            {...(read.items.length > MANY && { find: { label: p("con.find"), value: find, onFind: (to: string) => show({ find: to || undefined }) } })}
            {...(find.trim() && { count: pn("con.found", found.length) })} />
        </div>
      )}</Held>
      <ReadNotice error={read.unserved} what={p("read.connections")} />
      <p className="infile small soft">{sentences([...(read.others && read.short ? [p("ways.others")] : []), p("ways.private"), p("ways.kept")])}</p>
    </>
  );
}

/** What is wrong with one, or what it still waits for. */
const whyNot = (way: Connection) => whyOut(way) ?? (way.state === "yet" && p(yetOf(way)));
/** How one stands, with why where it is not as it should be, and what is to be done at its page. The hint is for the eye: the name of the row is what leads there. */
function HowItStands({ way, others }: { way: Connection; others: boolean }) {
  const { state, offers, being_tried: tried, way: by, asks } = way, why = whyNot(way), hint = (word: Word) => <span className="cp-go" aria-hidden="true">{p(word)}<ArrowRight className="i" /></span>;
  return (
    <>
      <Stands state={state} />
      {state === "not_set_up" && <> {hint(offers.includes("connect") ? "con.connect" : "con.look")}</>}
      {why && <span className="cp-do small">{sentences([why, !others && atHost(way)])}{((needs(state) && takes(way)) || halted(way)) && <> {hint(state === "waiting" || tried || halted(way) ? "con.look" : state === "no_key" ? "con.giveKey" : by === "paste" && asks[0] !== "token" ? "con.do.replace.key" : "con.again")}</>}</span>}
    </>
  );
}

/** The same as a row on a phone: how it stands, and of one that is not as it should be why. Its account, its key and since when stand at its own page. */
function inShort(way: Connection, others: boolean) {
  const { kind, state, last_written_at: last } = way, why = whyNot(way), stands = <Stands state={state} />;
  if (why) return { says: <Wants is={stands}>{sentences([why, !others && atHost(way)])}</Wants> };
  return { says: kind === "chat" && last ? <><span className="sr">{p("ways.wrote")}: </span>{age(last)}</> : purposeOf(way), value: state !== "not_set_up" ? stands : way.offers.includes("connect") && <span className="cp-go">{p("con.connect")}</span> };
}
