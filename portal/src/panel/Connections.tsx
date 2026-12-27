import type { ReactNode } from "react";
import { MapPin, Map as MapIcon, BrainCircuit, Search, Cable, type LucideIcon } from "lucide-react";
import type { Connection } from "../api/panel";
import { Brand } from "../gate/Brand";
import { LinkAgain } from "../manage/LinkAgain";
import { platformName } from "../shell/people";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { useConnections } from "./connected";
import { byNeed, Head, Stands } from "./parts";
import { p, type Word } from "./words";

/** What each provider is for, by the portal's own words; one it does not know is called as Nora calls it. */
const FOR: Record<string, [Word, LucideIcon]> = { models: ["ways.models", BrainCircuit], search: ["ways.search", Search], maps: ["ways.maps", MapIcon], life360: ["ways.positions", MapPin] };
export const nameOfWay = ({ id, kind }: Pick<Connection, "id" | "kind">) => (FOR[id] ? p(FOR[id][0]) : kind === "chat" ? platformName(id) : id);

/** Its own mark, or what stands for what it is for. */
export function MarkOf({ id, kind }: Pick<Connection, "id" | "kind">) { const Icon = FOR[id]?.[1] ?? Cable; return FOR[id] || kind !== "chat" ? <Icon className="i" aria-hidden="true" /> : <Brand of={id} />; }

/** Every account and provider she uses, and how each stands. One that was signed out is linked again here; the rest is to read. */
export function Connections({ told }: { told: Parameters<typeof useConnections>[0] }) {
  const read = useConnections(told);
  return (
    <>
      <Head title={p("page.connections")} lede={p("lede.connections")} />
      <Held read={read} what={p("read.connections")} many={6}>{({ items }) => (["chat", "provider"] as const).map((kind) => {
        const all = byNeed(items.filter((c) => (c.kind === "chat") === (kind === "chat")));
        return all.length > 0 && (
          <section className="blk" key={kind}>
            <h2>{p(`ways.${kind}`)}</h2>
            <ul className="cp-ways" data-kind={kind}>
              <li className="cp-named" aria-hidden="true"><span>{p("ways.service")}</span>{!read.unserved && <><span>{p("ways.account")}</span><span>{p("ways.key")}</span></>}<span>{p("ways.since")}</span>{kind === "chat" && <span>{p("ways.wrote")}</span>}<span>{p("ways.state")}</span></li>
              {all.map((way) => <Way key={way.id} way={way} short={!!read.unserved} />)}
            </ul>
          </section>
        );
      })}</Held>
      <ReadNotice error={read.unserved} what={p("read.connections")} />
      <p className="infile small soft">{p("ways.private")} {p("ways.kept")}</p>
    </>
  );
}

/** `short`: neither accounts nor keys are told. */
function Way({ way, short }: { way: Connection; short: boolean }) {
  const { id, kind, name, account, state, since, last_written_at: last, credential: key } = way, off = state === "not_set_up";
  return (
    <li className="cp-way" data-state={state}>
      <span className="cp-who"><span className="tile"><MarkOf id={id} kind={kind} /></span><b>{nameOfWay(way)}</b></span>
      {!short && <Told name={p("ways.account")}>{account ?? (kind !== "chat" && !off ? (id === "life360" ? "Life360" : name) : null)}</Told>}
      {!short && <Told soft name={p("ways.key")}>{key ? (key.by ? p("ways.keyed", { when: clock(key.since), name: key.by.name }) : p("ways.keyedOnly", { when: clock(key.since) })) : off ? null : p("ways.byPhone")}</Told>}
      <Told soft name={p("ways.since")}>{since && clock(since)}</Told>
      {kind === "chat" && <Told soft name={p("ways.wrote")}>{last && age(last)}</Told>}
      <span className="cp-is"><Stands state={state} /></span>
      {state === "needs_you" && <p className="cp-do small">{p(id === "whatsapp" ? "ways.out" : kind === "chat" ? "ways.signIn" : "ways.newKey")}</p>}
      {id === "whatsapp" && <LinkAgain out={state === "needs_you"} />}
    </li>
  );
}

/** One value under its name. Where there is a head over the column the name is for whoever hears the row; what is not known keeps its place alone. */
const Told = ({ name, soft, children }: { name: string; soft?: boolean; children: ReactNode }) => <span data-void={!children || undefined} className={soft ? "cp-told soft" : "cp-told"}>{children && <><span className="cp-name">{name} </span>{children}</>}</span>;
