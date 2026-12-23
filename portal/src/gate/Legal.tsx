import { Link } from "@tanstack/react-router";
import { ChevronLeft } from "lucide-react";
import { t, type MessageKey } from "../i18n";

/** Fixed text anyone can read without signing in. */
export function Legal({ page }: { page: "privacy" | "terms" }) {
  const parts: [MessageKey, MessageKey][] =
    page === "privacy"
      ? [["privacy.h1", "privacy.p1"], ["privacy.h2", "privacy.p2"], ["privacy.h3", "privacy.p3"], ["privacy.leaves", "privacy.leavesText"], ["privacy.h4", "privacy.p4"]]
      : [["terms.h1", "terms.p1"], ["terms.h2", "terms.p2"], ["terms.h3", "terms.p3"]];
  return (
    <div className="prose">
      <Link to="/sign-in" className="back" style={{ justifySelf: "start" }}><ChevronLeft className="i" aria-hidden="true" />Nora</Link>
      <h1>{t(page === "privacy" ? "legal.privacy" : "legal.terms")}</h1>
      <p className="small soft">{t("legal.draft")}</p>
      {parts.map(([h, p]) => (
        <section key={h}>
          <h2>{t(h)}</h2>
          <p>{t(p)}</p>
        </section>
      ))}
    </div>
  );
}
