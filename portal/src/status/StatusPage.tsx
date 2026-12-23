import { useQuery } from "@tanstack/react-query";
import { Refused, Unavailable, Unserved } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { Rosette } from "../thread/Rosette";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Status } from "./Status";

/** She was asked properly and no answer came. */
const silent = (error: unknown) => error instanceof Unavailable && !(error instanceof Refused || error instanceof Unserved);

/** How each part of Nora is doing, for everyone signed in (docs/design/web/status.md). */
export default function StatusPage() {
  const read = useQuery(q.health);
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("nav.status")}</h1>
          <p className="soft">{t("status.lede")}</p>
        </div>
      </div>
      {silent(read.error) && !read.data
        // Without an answer there is no part to speak of; that she gives none is what there is to say.
        ? <div className="weft"><header><div><h2>{t("status.silent")}</h2><ReadNotice error={read.error} what={t("read.health")} /></div><Rosette size={132} /></header></div>
        : <Held read={read} what={t("read.health")} many={6} none={t("status.nothing")}>{() => <Status read={read.data!} />}</Held>}
    </div>
  );
}
