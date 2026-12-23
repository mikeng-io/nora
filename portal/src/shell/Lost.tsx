import { Link } from "@tanstack/react-router";
import { t } from "../i18n";
import { useOwnName } from "./tab";

/** An address the portal does not have. */
export function NoPage() {
  useOwnName(t("lost.title"));
  return (
    <main className="in">
      <h1>{t("lost.title")}</h1>
      <p className="soft">{t("lost.line")}</p>
      <Link to="/" className="b" style={{ marginTop: 24 }}>{t("lost.home")}</Link>
    </main>
  );
}

/** A part that could not be drawn, most often because its code did not arrive. */
export function Broken() {
  return (
    <div className="in" role="alert">
      <p>{t("lost.broken")}</p>
      <button className="b" style={{ marginTop: 16 }} onClick={() => location.reload()}>{t("lost.again")}</button>
    </div>
  );
}
