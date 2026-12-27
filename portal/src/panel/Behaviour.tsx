import { useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Switch } from "@portal/ui/switch";
import { Unserved, type Schemas } from "../api/client";
import { panel, type Declared, type DoctrineLayer, type Setting, type Value } from "../api/panel";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { language, parts, t } from "../i18n";
import { nameOf } from "../shell/people";
import { withProof } from "../shell/proof";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { useActHere } from "../you/keyboard";
import { counted, Facts, Head } from "./parts";
import type { useSetup } from "./pages";
import { p } from "./words";

type Setup = Schemas["SetupItem"];
const AREAS = ["thinks", "does", "speaks", "keeps"] as const;
/** A setting whose release has no words in this language is called by its own name. */
export const declared = ({ id, words }: Setting): Declared => words[language.get()] ?? { name: id, about: "", choices: {}, unit: null };
/** A value as its declaration calls it. */
export function valued(value: Value, { choices, unit }: Declared): string {
  if (typeof value === "boolean") return p(value ? "set.on" : "set.off");
  if (typeof value === "number") return unit ? `${counted(value)} ${unit}` : counted(value);
  return value ? (choices[value] ?? value) : p("set.nothing");
}

/** How she behaves: every setting with what it does and where its value comes from, drawn from what Nora declares, and the feature that is switched here. */
export function Behaviour({ told: { setup, error }, may }: { told: Pick<ReturnType<typeof useSetup>, "setup" | "error">; /** Whether her settings are for them to see. */ may: boolean }) {
  const read = useQuery({ ...panel.settings, enabled: may }), layers = useQuery({ ...panel.layers, enabled: may }), all = read.data?.payload?.items, untold = !all && (!may || !!read.error || !!read.data);
  return (
    <>
      <Head title={p("page.behaviour")} lede={p("lede.behaviour")} />
      {all?.some((s) => !s.runs_known && !s.readers.length) && <p className="note" role="status">{p("set.runsUntold")}</p>}
      <div className="cp-halves">
        {(!setup || setup.features.length > 0) && <section><h2>{p("area.features")}</h2>{setup ? setup.features.map((f) => <Feature key={f.id} feature={f} />) : <p className="soft" role="status">{p("feature.untold")}</p>}</section>}
        {untold && setup && setup.models.length > 0 && <section><h2>{t("manage.nora.models")}</h2><Facts all={setup.models.map((m) => [t(`manage.nora.job.${m.job}`), m.name])} /></section>}
        {may && !read.error && !read.data && <Held read={read} what={p("read.settings")} many={6}>{() => null}</Held>}
        {all && AREAS.map((area) => {
          const some = all.filter((s) => s.area === area);
          return some.length > 0 && <section key={area}><h2>{p(`area.${area}`)}</h2><ul className="cp-sets">{some.map((s) => <Told key={s.id} setting={s} />)}</ul></section>;
        })}
        {may && (layers.data?.payload || (layers.error && !(layers.error instanceof Unserved))) && <section><h2>{p("area.doctrine")}</h2><GoesBy read={layers} /></section>}
      </div>
      {!setup && <ReadNotice error={error} what={t("read.setup")} />}
      <ReadNotice error={read.error} what={p("read.settings")} shownAt={read.data && read.dataUpdatedAt} />
      <p className="infile small soft">{p("set.toRead")}</p>
    </>
  );
}

function Told({ setting }: { setting: Setting }) {
  const words = declared(setting), { value, standard, runs, ignored, at_host: atHost, changed_at: at, changed_by: by } = setting, is = value === null ? p("set.none") : valued(value, words);
  return (
    <li>
      <span><b>{words.name}</b><span className="small soft">{words.about}</span></span>
      <span>
        <strong>{is}</strong>
        {(atHost || value !== null) && <span className="small soft">{atHost ? p("set.host") : standard || ignored !== null || !at ? p("set.default") : by ? p("set.by", { when: clock(at), name: nameOf(by) }) : p("set.at", { when: clock(at) })}</span>}
      </span>
      {ignored !== null && <span className="small cp-later">{p("set.ignored", { value: valued(ignored, words), holds: is })}</span>}
      {runs !== null && value !== null && <span className="small cp-later">{p("set.runs", { now: valued(runs, words), next: is })}</span>}
    </li>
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
