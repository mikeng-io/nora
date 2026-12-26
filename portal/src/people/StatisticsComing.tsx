import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import { t } from "../i18n";
import { Waiting } from "../shell/states";

/** The room that the last days take, before what draws them is there. They are asked for meanwhile, so that the one does not wait for the other. */
export function StatisticsComing({ person }: { person: string }) {
  useQuery(q.statistics(person, 7));
  return <section className="blk stat"><div className="stat-top"><h2>{t("stat.title")}</h2></div><Waiting what={t("stat.title")} many={4} /></section>;
}
