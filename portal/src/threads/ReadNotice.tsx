import { SignedOut, Unavailable } from "../api/client";
import { t } from "../i18n";
import { clock } from "../time";

/** Says why a read is missing, and how old what is still shown is. */
export function ReadNotice({ error, what, shownAt }: { error: unknown; what: string; shownAt?: number | undefined }) {
  if (!error) return null;
  if (error instanceof SignedOut) return <p className="note bad" role="status">{t("read.signedOut")}</p>;
  const lead = t(error instanceof Unavailable ? "read.cantRead" : "read.couldNotShow", { what });
  const tail = shownAt ? ` ${t("read.shownAt", { time: clock(new Date(shownAt).toISOString()) })}` : "";
  return <p className="note bad" role="status">{lead + tail}</p>;
}
