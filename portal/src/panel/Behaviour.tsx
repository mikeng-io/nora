import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Switch } from "@portal/ui/switch";
import { Unserved, type Schemas } from "../api/client";
import { panel, type Declared, type Setting, type Value } from "../api/panel";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { language, parts, t } from "../i18n";
import { withProof } from "../shell/proof";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { useActHere } from "../you/keyboard";
import { counted, Facts, Head } from "./parts";
import type { useSetup } from "./pages";
import { p } from "./words";

type Setup = Schemas["SetupItem"];
const AREAS = ["thinks", "does", "speaks", "keeps"] as const;
export const declared = (setting: Setting): Declared => setting.words[language.get()];
/** A value as its declaration calls it. */
export function valued(value: Value, { choices, unit }: Declared): string {
  if (typeof value === "boolean") return p(value ? "set.on" : "set.off");
  if (typeof value === "number") return unit ? `${counted(value)} ${unit}` : counted(value);
  return choices?.[value] ?? value;
}

/** How she behaves: every setting with what it does and where its value comes from, drawn from what Nora declares, and the feature that is switched here. */
export function Behaviour({ told: { setup, error } }: { told: Pick<ReturnType<typeof useSetup>, "setup" | "error"> }) {
  const read = useQuery(panel.settings), unserved = read.error instanceof Unserved;
  return (
    <>
      <Head title={p("page.behaviour")} lede={p("lede.behaviour")} />
      <div className="cp-halves">
        {(!setup || setup.features.length > 0) && <section><h2>{p("area.features")}</h2>{setup ? setup.features.map((f) => <Feature key={f.id} feature={f} />) : <p className="soft" role="status">{p("feature.untold")}</p>}</section>}
        {unserved && setup && setup.models.length > 0 && <section><h2>{t("manage.nora.models")}</h2><Facts all={setup.models.map((m) => [t(`manage.nora.job.${m.job}`), m.name])} /></section>}
        {!read.error && !read.data && <Held read={read} what={p("read.settings")} many={6}>{() => null}</Held>}
        {read.data?.payload && AREAS.map((area) => {
          const all = read.data.payload!.items.filter((s) => s.area === area);
          return all.length > 0 && <section key={area}><h2>{p(`area.${area}`)}</h2><ul className="cp-sets">{all.map((s) => <Told key={s.id} setting={s} />)}</ul></section>;
        })}
        {read.data?.payload && <section><h2>{p("area.doctrine")}</h2><Facts all={(["character", "law", "practice"] as const).map((layer) => [p(`doctrine.${layer}`), p("doctrine.version", { version: read.data.payload!.doctrine[layer] })])} /></section>}
      </div>
      {!setup && <ReadNotice error={error} what={t("read.setup")} />}
      <ReadNotice error={read.error} what={p("read.settings")} shownAt={read.data && read.dataUpdatedAt} />
      <p className="infile small soft">{p("set.toRead")}</p>
    </>
  );
}

function Told({ setting }: { setting: Setting }) {
  const words = declared(setting), { value, standard, runs, changed } = setting;
  return (
    <li>
      <span><b>{words.name}</b><span className="small soft">{words.about}</span></span>
      <span>
        <strong>{valued(value, words)}</strong>
        <span className="small soft">{standard || !changed ? p("set.default") : changed.by ? p("set.by", { when: clock(changed.at), name: changed.by.name }) : p("set.at", { when: clock(changed.at) })}</span>
      </span>
      {runs !== null && <span className="small cp-later">{p("set.runs", { now: valued(runs, words), next: valued(value, words) })}</span>}
    </li>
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
