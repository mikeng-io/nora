import { useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useDeferredValue } from "react";
import { Button } from "@portal/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@portal/ui/input-group";
import { Switch } from "@portal/ui/switch";
import { Unserved, type Schemas } from "../api/client";
import { panel, type DoctrineLayer, type Setting } from "../api/panel";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { parts, t } from "../i18n";
import { withProof } from "../shell/proof";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { useActHere } from "../you/keyboard";
import { useConnections } from "./connected";
import { addressOfWay } from "./Connections";
import { Facts, Head } from "./parts";
import type { useSetup } from "./pages";
import { declared, SettingRow } from "./Setting";
import { useView } from "./view";
import { p, pn } from "./words";

type Setup = Schemas["SetupItem"];
/** Whether a setting is meant by some words: by what it is called, what it does, what may be chosen there, or its name in the declaration. */
export function meant(setting: Setting, words: string): boolean {
  const { name, about, choices } = declared(setting), all = [name, about, setting.id, p(`area.${setting.area}`), ...Object.values(choices)].join(" ").toLowerCase();
  return words.toLowerCase().split(/\s+/).every((word) => all.includes(word));
}

/** How a value of a provider stands, where one is chosen: undefined where there is nothing to say of it. */
export type KeyOf = { how: "none" | "paused" | "untold"; at: string | null };

/** How she behaves: every setting with what it does and where its value comes from, drawn from what Nora declares and changed where it stands, and the feature that is switched here. `item`: the setting whose own address was opened. `may`: whether her settings are for them to see, and `accounts`, whether her connections are. */
export function Behaviour({ told, item, may, accounts }: { told: Pick<ReturnType<typeof useSetup>, "setup" | "error">; item?: string | undefined; may: boolean; accounts: boolean }) {
  const { setup, error } = told, ways = useConnections(told, accounts);
  const read = useQuery({ ...panel.settings, enabled: may }), layers = useQuery({ ...panel.layers, enabled: may }), modelsAlone = !read.data?.payload && (!may || !!read.error || !!read.data), [{ find = "" }, show] = useView(), sought = useDeferredValue(find.trim());
  const all = read.data?.payload?.items ?? [], found = sought ? all.filter((s) => meant(s, sought)) : all, waits = all.filter((s) => s.runs !== null).length, untold = all.some((s) => !s.runs_known && !s.readers.length);
  // Nora takes a provider that she has no key for, so it is said before one is chosen.
  const keyOf = (name: string): KeyOf | undefined => {
    const way = ways.items.find((c) => c.id === `models.${name}` || c.id === name);
    if (!way) return accounts ? undefined : { how: "untold", at: null };
    return !way.credential ? { how: "none", at: addressOfWay(way.id) } : way.state === "paused" ? { how: "paused", at: addressOfWay(way.id) } : undefined;
  };
  const area = (of: Setting["area"]) => {
    const some = found.filter((s) => s.area === of);
    return some.length > 0 && <section><h2>{p(`area.${of}`)}</h2><ul className="cp-sets">{some.map((s) => <SettingRow key={s.id} setting={s} all={all} sought={s.id === item} {...(s.id.endsWith(".provider") && { keyOf })} />)}</ul></section>;
  };
  return (
    <>
      <Head title={p("page.behaviour")} lede={p("lede.behaviour")} />
      {all.length > 0 && (
        <div className="cp-find">
          <InputGroup>
            <InputGroupAddon><Search className="i" aria-hidden="true" /></InputGroupAddon>
            <InputGroupInput type="search" aria-label={p("find.setting")} placeholder={p("find.setting")} maxLength={64} value={find} onChange={(e) => show({ find: e.target.value || undefined })} />
          </InputGroup>
          <span className="small soft" role="status">{sought && pn("find.found", found.length)}</span>
        </div>
      )}
      {waits > 0 && !sought && <p className="note" role="status"><span><b>{pn("set.waits", waits)}.</b> {p("set.waitsNote")}</span></p>}
      {untold && !sought && <p className="note" role="status">{p("set.runsUntold")}</p>}
      {all.length > 0 && !found.length && <div className="cp-empty"><p>{p("find.none")}</p><Button variant="outline" onClick={() => show({ find: undefined })}>{p("find.clear")}</Button></div>}
      {/* Each part keeps its side, for what is asked in one would else push the next to the other. */}
      <div className="cp-sides">
        <div>
          {!sought && (!setup || setup.features.length > 0) && <section><h2>{p("area.features")}</h2>{setup ? setup.features.map((f) => <Feature key={f.id} feature={f} />) : <p className="soft" role="status">{p("feature.untold")}</p>}</section>}
          {modelsAlone && setup && setup.models.length > 0 && <section><h2>{t("manage.nora.models")}</h2><Facts all={setup.models.map((m) => [t(`manage.nora.job.${m.job}`), m.name])} /></section>}
          {may && !read.error && !read.data && <Held read={read} what={p("read.settings")} many={6}>{() => null}</Held>}
          {area("thinks")}{area("does")}
        </div>
        <div>
          {area("speaks")}{area("keeps")}
          {!sought && may && (layers.data?.payload || (layers.error && !(layers.error instanceof Unserved))) && <section><h2>{p("area.doctrine")}</h2><GoesBy read={layers} /></section>}
        </div>
      </div>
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
function Feature({ feature: { id, on, changed_by: by, changed_at: at } }: { feature: Setup["features"][number] }) {
  const client = useQueryClient(), { act, busy, failure } = useActHere(), name = `feature-${id}`;
  const turn = async (to: boolean) => {
    await act((person) => withProof(() => submit("/v1/management/operations", person, { kind: to ? "turn_on_feature" : "turn_off_feature", subject: id })));
    // Whatever was answered, how it stands now is read and not taken for granted.
    await Promise.all([q.setup, q.installation].map(({ queryKey }) => client.invalidateQueries({ queryKey })));
  };
  return (
    <>
      <div className="kept">
        <div>
          <b id={name}>{t(`manage.nora.feature.${id}`)}</b>
          <span className="small soft">{t(`manage.nora.feature.${id}.note`)}</span>
          {at && <span className="small soft">{parts([t(on ? "manage.nora.feature.on" : "manage.nora.feature.off", { when: clock(at) }), by?.name && t("manage.change.by", { name: by.name })])}</span>}
        </div>
        <Switch nativeButton render={<button type="button" />} aria-labelledby={name} checked={on} disabled={busy} onCheckedChange={(to) => void turn(to)} />
      </div>
      {failure}
    </>
  );
}
