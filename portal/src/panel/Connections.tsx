import { MapPin, Map as MapIcon, BrainCircuit, Search, Cable, type LucideIcon } from "lucide-react";
import type { Schemas } from "../api/client";
import type { Connection } from "../api/panel";
import { Brand } from "../gate/Brand";
import { LinkAgain } from "../manage/LinkAgain";
import { platformName } from "../shell/people";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { useConnections } from "./connected";
import { Head, Stands } from "./parts";
import { p, type Word } from "./words";

/** What each provider is for, by the portal's own words; one it does not know is called as Nora calls it. */
const FOR: Record<string, [Word, LucideIcon]> = { models: ["ways.models", BrainCircuit], search: ["ways.search", Search], maps: ["ways.maps", MapIcon], life360: ["ways.positions", MapPin] };
export const nameOfWay = ({ id, kind }: Pick<Connection, "id" | "kind">) => (FOR[id] ? p(FOR[id][0]) : kind === "chat" ? platformName(id) : id);

/** Every account and provider she uses, and how each stands. One that was signed out is linked again here; the rest is to read. */
export function Connections({ setup }: { setup: Schemas["SetupItem"] | null }) {
  const read = useConnections(setup);
  return (
    <>
      <Head title={p("page.connections")} lede={p("lede.connections")} />
      <Held read={read} what={p("read.connections")} many={6}>{({ items }) => (["chat", "provider"] as const).map((kind) => {
        const all = items.filter((c) => c.kind === kind);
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
  const { id, kind, name, account, state, since, last_written_at: last, credential: key } = way, Icon = FOR[id]?.[1] ?? Cable, off = state === "not_set_up";
  return (
    <li className="cp-way" data-state={state}>
      <span className="cp-who"><span className="tile">{FOR[id] || kind === "provider" ? <Icon className="i" aria-hidden="true" /> : <Brand of={id} />}</span><b>{nameOfWay(way)}</b></span>
      {!short && <span data-name={p("ways.account")}>{account ?? (kind === "provider" && !off ? (id === "life360" ? "Life360" : name) : null)}</span>}
      {!short && <span data-name={p("ways.key")} className="soft">{key ? (key.by ? p("ways.keyed", { when: clock(key.since), name: key.by.name }) : p("ways.keyedOnly", { when: clock(key.since) })) : off ? null : p("ways.byPhone")}</span>}
      <span data-name={p("ways.since")} className="soft">{since && clock(since)}</span>
      {kind === "chat" && <span data-name={p("ways.wrote")} className="soft">{last && age(last)}</span>}
      <span className="cp-is"><Stands state={state} /></span>
      {id === "whatsapp" && <LinkAgain out={state === "needs_you"} />}
    </li>
  );
}
