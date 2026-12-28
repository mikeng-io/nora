import { useQuery } from "@tanstack/react-query";
import { lazy } from "react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { Late } from "../shell/Late";
import { onPhone } from "../shell/phone";
import { useManages } from "../shell/session";
import { Waiting } from "../shell/states";
import { Rosette } from "../thread/Rosette";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Status } from "./Status";
import { silent } from "./vitals";

const onPhones = () => import("./OnPhone"), OnPhone = lazy(onPhones);
// A phone needs it at once, so it does not wait for what is read.
if (onPhone.get()) void onPhones().catch(() => {});

/** Health: how each part of Nora is doing, for everyone signed in (docs/design/web/status.md). */
export default function StatusPage() {
  return <div className="in wide"><Vitals title={t("nav.health")} /></div>;
}

/** The same wherever it stands. `barred`: whether it is in the control panel, where a phone has a bar at its foot. */
export function Vitals({ title, barred = false }: { title: string; barred?: boolean }) {
  const read = useQuery(q.health), phone = onPhone.use();
  // Whoever looks after something finds more in each part, so that is asked for beside it and not after.
  useManages();
  const phones = <Late meanwhile={<Waiting what={t("read.health")} many={6} />}><OnPhone read={read.data} error={read.error} barred={barred} /></Late>;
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
        ? phone ? phones : <div className="weft"><header><div><h2>{t("status.silent")}</h2><ReadNotice error={read.error} what={t("read.health")} /></div><Rosette size={132} /></header></div>
        : <Held read={read} what={t("read.health")} many={6} none={t("status.nothing")}>{() => (phone ? phones : <Status read={read.data!} />)}</Held>}
    </>
  );
}
