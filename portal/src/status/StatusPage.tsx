import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useManages } from "../shell/session";
import { Rosette } from "../thread/Rosette";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Status } from "./Status";
import { silent } from "./vitals";

/** How each part of Nora is doing, for everyone signed in (docs/design/web/status.md). */
export default function StatusPage() {
  return <div className="in wide"><Vitals title={t("nav.status")} /></div>;
}

/** The same wherever it stands; in the control panel it is called Health. `as`: what is known besides of what was read. */
export function Vitals({ title, as = (read) => read }: { title: string; as?: (read: Schemas["health.list"]) => Schemas["health.list"] }) {
  const read = useQuery(q.health);
  // Whoever looks after something finds more in each part, so that is asked for beside it and not after.
  useManages();
  return (
    <>
      <div className="top">
        <div>
          <h1>{title}</h1>
          <p className="soft">{t("status.lede")}</p>
        </div>
      </div>
      {silent(read.error) && !read.data
        // Without an answer there is no part to speak of; that she gives none is what there is to say.
        ? <div className="weft"><header><div><h2>{t("status.silent")}</h2><ReadNotice error={read.error} what={t("read.health")} /></div><Rosette size={132} /></header></div>
        : <Held read={read} what={t("read.health")} many={6} none={t("status.nothing")}>{() => <Status read={as(read.data!)} />}</Held>}
    </>
  );
}
