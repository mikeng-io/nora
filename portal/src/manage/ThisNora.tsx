import { useQuery, useQueryClient } from "@tanstack/react-query";
import { MapPin } from "lucide-react";
import type { ReactNode } from "react";
import { Switch } from "@portal/ui/switch";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { Brand } from "../gate/Brand";
import { listed, parts, t } from "../i18n";
import { platformName } from "../shell/people";
import { withProof } from "../shell/proof";
import { Held } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { useActHere } from "../you/keyboard";
import { LinkAgain } from "./LinkAgain";

type Setup = Schemas["SetupItem"];

/** How this installation is set up, for whoever looks after the primary unit. A feature of the web app is switched here, and a WhatsApp that was signed out can be mended; the rest is to read. */
export function ThisNora() {
  return <Held read={useQuery(q.setup)} what={t("read.setup")} many={6}>{({ items: [setup] }) => (setup ? <Told setup={setup} /> : null)}</Held>;
}

function Told({ setup }: { setup: Setup }) {
  const on = setup.parts.filter((p) => p.on), off = setup.parts.filter((p) => !p.on), named = (some: typeof on) => listed(some.map((p) => t(`manage.nora.part.${p.id}`)));
  return (
    <>
      <section className="blk">
        <h2>{t("manage.nora.features")}</h2>
        {setup.features.map((f) => <Feature key={f.id} feature={f} />)}
      </section>
      <section className="blk">
        <h2>{t("manage.nora.connections")}</h2>
        <ul className="rooms">{setup.connections.map((way) => <Way key={way.id} way={way} />)}</ul>
      </section>
      <section className="blk">
        <h2>{t("manage.nora.models")}</h2>
        <Facts all={setup.models.map((m) => [t(`manage.nora.job.${m.job}`), m.name])} />
      </section>
      <section className="blk">
        <h2>{t("manage.nora.parts")}</h2>
        <Facts all={[[t("manage.nora.on"), on.length > 0 && named(on)], [t("manage.nora.off"), off.length > 0 && named(off)], [t("manage.nora.plugins"), setup.plugins.length > 0 && listed(setup.plugins)]]} />
      </section>
      {(setup.version || setup.started_at) && (
        <section className="blk">
          <h2>{t("manage.nora.version")}</h2>
          <Facts all={[[t("manage.nora.runs"), setup.version], [t("manage.nora.runsSince"), setup.started_at && clock(setup.started_at)]]} />
        </section>
      )}
      <p className="infile small soft">{t("manage.nora.inFile")}</p>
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

const MOOD: Record<Setup["connections"][number]["state"], string> = { connected: "st sent", partly: "st", needs_you: "st refused", not_working: "st refused", unknown: "st soft", off: "st soft" };

function Way({ way: { id, state, since, last_message_at: last } }: { way: Setup["connections"][number] }) {
  return (
    <li className="wayin" data-state={state}>
      <span className="tile">{id === "life360" ? <MapPin className="i" aria-hidden="true" /> : <Brand of={id} />}</span>
      <span>
        <b>{id === "life360" ? "Life360" : platformName(id)}</b>
        <span className="small soft">{parts([since && t("manage.nora.since", { when: clock(since) }), last && t("manage.nora.last", { when: age(last) })])}</span>
        {state === "needs_you" && <span className="small">{t("manage.nora.needsYou")}</span>}
      </span>
      <span className={MOOD[state]}>{t(`manage.nora.state.${state}`)}</span>
      {id === "whatsapp" && <LinkAgain out={state === "needs_you"} />}
    </li>
  );
}

/** What is known, by its name; what is not is left out. */
const Facts = ({ all }: { all: [string, ReactNode][] }) => <dl className="told">{all.map(([name, value]) => value && <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
