import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { NoPage } from "../shell/Lost";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { useApps } from "./apps";

/** The way to each app that somebody enters as who they are here. It leads there in this tab: no other site is ever shown inside the portal. */
export function GamePage() {
  const { data, error } = useQuery(q.installation), apps = useApps();
  if (data && !apps.length) return <NoPage />;
  return (
    <div className="in">
      <h1>{t("nav.game")}</h1>
      <p className="soft">{t("game.lede")}</p>
      {!data && (error ? <ReadNotice error={error} what={t("read.game")} /> : <Waiting what={t("read.game")} />)}
      <ul className="list" style={{ marginTop: 24 }}>
        {apps.map(({ name, url }) => (
          <li key={url}><div className="li"><div><b>{name}</b><div className="small soft">{new URL(url).host}</div></div><a className="b pri" href={url}>{t("game.enter", { name })}<ArrowRight className="i" aria-hidden="true" /></a></div></li>
        ))}
      </ul>
    </div>
  );
}
