import { useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useDeferredValue, useState, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Switch } from "@portal/ui/switch";
import { Unserved, type Schemas } from "../api/client";
import { panel, type DoctrineLayer, type Setting } from "../api/panel";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { parts, t } from "../i18n";
import { onPhone } from "../shell/phone";
import { withProof } from "../shell/proof";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { useActHere } from "../you/keyboard";
import { Below } from "./Below";
import { useConnections, type Asking } from "./connected";
import { addressOfWay, whereKeys, type KeyAt } from "./Connections";
import { Line } from "./Line";
import { useOver } from "./over";
import { Facts, Head } from "./parts";
import { declared, SettingRow } from "./Setting";
import { Finds } from "./sort";
import { ifTheirs } from "./steady";
import { useView } from "./view";
import { p, pn } from "./words";

type Setup = Schemas["SetupItem"];
/** Whether a setting is meant by some words: by what it is called, what it does, what may be chosen there, or its name in the declaration. */
export function meant(setting: Setting, words: string): boolean {
  const { name, about, choices } = declared(setting), all = [name, about, setting.id, p(`area.${setting.area}`), ...Object.values(choices)].join(" ").toLowerCase();
  return words.toLowerCase().split(/\s+/).every((word) => all.includes(word));
}

/** How a value of a provider stands, where one is chosen: undefined where there is nothing to say of it. */
export type KeyOf = { how: "none" | "paused" | "untold"; at: KeyAt };

/** Something under a heading, with about how many rows it has, and whether what is looked for is not in it. */
type Group = [rows: number, is: ReactNode, out?: boolean];
/** Those that have something in it on two sides of about the same height, in their order: one side is read to its end, and then the other. By all of its rows and by nothing else, for neither what is opened in one nor what is looked for may push one to the other side: it would be made anew there, and lose what was begun in it. */
export function sides(groups: Group[]): [Group[], Group[]] {
  // A heading is as high as half a row.
  const some = groups.filter(([rows]) => rows > 0), high = (all: Group[]) => all.reduce((sum, [rows]) => sum + rows + 0.5, 0), parted = some.map((_, i): [Group[], Group[]] => [some.slice(0, i + 1), some.slice(i + 1)]);
  return parted.reduce((best, now) => (Math.max(...now.map(high)) < Math.max(...best.map(high)) ? now : best), [some, []]);
}

/** How she behaves: every setting with what it does and where its value comes from, drawn from what Nora declares and changed where it stands, and the feature that is switched here. `item`: the setting whose own address was opened. `may`: whether her settings are for them to see, and `accounts`, whether her connections are. */
export function Behaviour({ told, item, may, accounts }: { told: Asking; item?: string | undefined; may: boolean; accounts: boolean }) {
  const { setup, error } = told, ways = useConnections(told, accounts);
  const read = ifTheirs(may, useQuery({ ...panel.settings, enabled: may })), layers = ifTheirs(may, useQuery({ ...panel.layers, enabled: may })), modelsAlone = !read.data?.payload && (!may || !!read.error || !!read.data), [{ find = "" }, show] = useView(), phone = onPhone.use(), [open, over] = useOver(), [left, setLeft] = useState(false), sought = useDeferredValue(find.trim());
  const all = read.data?.payload?.items ?? [], found = sought ? all.filter((s) => meant(s, sought)) : all, waits = all.filter((s) => s.runs !== null).length, untold = all.some((s) => !s.runs_known && !s.readers.length);
  // Nora takes a provider that she has no key for, so it is said before one is chosen.
  const keyOf = (name: string): KeyOf | undefined => {
    const way = ways.items.find((c) => c.id === `models.${name}` || c.id === name);
    if (!way) return accounts && !ways.others ? undefined : { how: "untold", at: null };
    return !way.credential ? { how: "none", at: whereKeys(ways, accounts)(way.id) } : way.state === "paused" ? { how: "paused", at: { to: addressOfWay(way.id) } } : undefined;
  };
  const area = (of: Setting["area"]): Group => {
    // What is not looked for is out of sight and stays as it is, with what was begun in it.
    const some = all.filter((s) => s.area === of), out = !some.some((s) => found.includes(s));
    return [some.length, <section key={of} hidden={out}><h2>{p(`area.${of}`)}</h2><ul className="cp-sets">{some.map((s) => <SettingRow key={s.id} setting={s} all={all} out={!found.includes(s)} sought={s.id === item} {...(phone && { over: { open: open === s.id || (s.id === item && !left), to: (to: boolean) => { if (!to) setLeft(true); if (to !== (open === s.id)) over(to ? s.id : null); } } })} keyAt={whereKeys(ways, accounts)} {...(s.id.endsWith(".provider") && { keyOf })} />)}</ul></section>, out];
  };
  const goesBy = may && (layers.data?.payload || (layers.error && !(layers.error instanceof Unserved)));
  const groups: Group[] = [
    [setup ? setup.features.length : 1, <section key="features" hidden={!!sought}><h2>{p("area.features")}</h2>{setup ? setup.features.map((f) => <Feature key={f.id} feature={f} {...(phone && { over: { open: open === f.id, to: (to: boolean) => over(to ? f.id : null) } })} />) : <p className="soft" role="status">{p("feature.untold")}</p>}</section>, !!sought],
    [modelsAlone && setup?.models.length ? 1 : 0, <section key="models" hidden={!!sought}><h2>{t("manage.nora.models")}</h2><Facts all={setup?.models.map((m) => [t(`manage.nora.job.${m.job}`), m.name]) ?? []} /></section>, !!sought],
    [may && !read.error && !read.data ? 6 : 0, <Held key="read" read={read} what={p("read.settings")} many={6}>{() => null}</Held>],
    area("thinks"), area("does"), area("speaks"), area("keeps"),
    [goesBy ? 1 : 0, <section key="doctrine" hidden={!!sought}><h2>{p("area.doctrine")}</h2><GoesBy read={layers} /></section>, !!sought],
  ];
  return (
    <>
      <Head title={p("page.behaviour")} lede={p("lede.behaviour")} />
      {all.length > 0 && (
        <Finds label={p("find.setting")} value={find} onFind={(to) => show({ find: to || undefined })} says={sought && pn("find.found", found.length)} />
      )}
      {waits > 0 && !sought && <p className="note" role="status"><span>{/* A phone says what that means where one of them is opened. */ phone ? <b>{pn("set.waits", waits)}</b> : <><b>{pn("set.waits", waits)}.</b> {p("set.waitsNote")}</>}</span></p>}
      {untold && !sought && <p className="note" role="status">{p("set.runsUntold")}</p>}
      {all.length > 0 && !found.length && <div className="cp-empty"><p>{p("find.none")}</p><Button variant="outline" onClick={() => show({ find: undefined })}>{p("find.clear")}</Button></div>}
      <div className="cp-sides">{sides(groups).map((some, i) => <div key={i} hidden={some.every(([, , out]) => out)}>{some.map(([, is]) => is)}</div>)}</div>
      {!setup && <ReadNotice error={error} what={t("read.setup")} />}
      <ReadNotice error={read.error} what={p("read.settings")} shownAt={read.data && read.dataUpdatedAt} />
    </>
  );
}

/** Which version of each layer of her doctrine runs, or that it can't be told: a start that recorded none leaves the list short. */
function GoesBy({ read: { data, error, dataUpdatedAt } }: { read: UseQueryResult<{ payload: { items: DoctrineLayer[]; complete: boolean } | null }> }) {
  const { items = [], complete = true } = data?.payload ?? {};
  return (
    <>
      {items.length > 0 && <Facts all={items.map(({ id, version, since }) => [p(`doctrine.${id}`), <>{p("doctrine.version", { version })} <span className="soft">{p("doctrine.since", { when: clock(since) })}</span></>])} />}
      {!complete && <p className="soft" role="status">{p("doctrine.untold")}</p>}
      <ReadNotice error={error} what={p("area.doctrine")} shownAt={data && dataUpdatedAt} />
    </>
  );
}

/** A page that everybody's web app has or has not. Once it is switched, this one follows at once and the others when they next ask. */
function Feature({ feature: { id, on, changed_by: by, changed_at: at }, over }: { feature: Setup["features"][number]; over?: Parameters<typeof SettingRow>[0]["over"] }) {
  const client = useQueryClient(), { act, busy, failure } = useActHere(), name = `feature-${id}`;
  const turn = async (to: boolean) => {
    await act((person) => withProof(() => submit("/v1/management/operations", person, { kind: to ? "turn_on_feature" : "turn_off_feature", subject: id })));
    // Whatever was answered, how it stands now is read and not taken for granted.
    await Promise.all([q.setup, q.installation].map(({ queryKey }) => client.invalidateQueries({ queryKey })));
  };
  const called = t(`manage.nora.feature.${id}`), note = t(`manage.nora.feature.${id}.note`), since = at && parts([t(on ? "manage.nora.feature.on" : "manage.nora.feature.off", { when: clock(at) }), by?.name && t("manage.change.by", { name: by.name })]);
  const control = (named: string) => <Switch nativeButton render={<button type="button" />} aria-labelledby={named} checked={on} disabled={busy} onCheckedChange={(to) => void turn(to)} />;
  if (over) return (
    <>
      <div className="cp-sets"><Line id={name} name={called} onOpen={() => over.to(true)}>{control(name)}</Line></div>
      <Below title={called} open={over.open} onOpen={over.to}><p className="soft">{note}</p>{since && <p className="small soft">{since}</p>}</Below>
      {failure}
    </>
  );
  return (
    <>
      <div className="kept">
        <div>
          <b id={name}>{called}</b>
          <span className="small soft">{note}</span>
          {since && <span className="small soft">{since}</span>}
        </div>
        {control(name)}
      </div>
      {failure}
    </>
  );
}
