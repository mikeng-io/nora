import type { Schemas } from "../api/client";
import { listed, t } from "../i18n";
import { clock } from "../time";
import { Facts, Head } from "./parts";
import { p } from "./words";

/** What runs here, to read: the version, the optional parts and what may be told of the host. */
export function Instance({ setup }: { setup: Schemas["SetupItem"] }) {
  const named = (on: boolean) => { const some = setup.parts.filter((x) => x.on === on); return some.length > 0 && listed(some.map((x) => t(`manage.nora.part.${x.id}`))); };
  return (
    <>
      <Head title={p("page.instance")} lede={p("lede.instance")} />
      <div className="cp-halves">
        <section><h2>{t("manage.nora.version")}</h2><Facts all={[[t("manage.nora.runs"), setup.version], [t("manage.nora.runsSince"), setup.started_at && clock(setup.started_at)]]} /></section>
        <section><h2>{t("manage.nora.parts")}</h2><Facts all={[[t("manage.nora.on"), named(true)], [t("manage.nora.off"), named(false)], [t("manage.nora.plugins"), setup.plugins.length > 0 && listed(setup.plugins)]]} /></section>
      </div>
    </>
  );
}
