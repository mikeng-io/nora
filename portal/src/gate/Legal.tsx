import { Link, useRouter } from "@tanstack/react-router";
import { ChevronLeft } from "lucide-react";
import type { MouseEvent } from "react";
import { inLanguage, t, type MessageKey } from "../i18n";
import { BRITISH } from "../time";

const PARTS: Record<"privacy" | "terms", [MessageKey, MessageKey][]> = {
  privacy: (["keeps", "held", "where", "faces", "who", "leaves", "forget", "device"] as const).map((k) => [`privacy.${k}`, `privacy.${k}Text`]),
  terms: [["terms.h1", "terms.p1"], ["terms.h2", "terms.p2"], ["terms.h3", "terms.p3"]],
};

/** When either text was last changed. */
const CHANGED = Date.UTC(2026, 11, 25);
const written = inLanguage((l) => new Intl.DateTimeFormat(BRITISH(l), { dateStyle: "long", timeZone: "UTC" }));

/** Fixed text anyone can read without signing in. */
export function Legal({ page }: { page: "privacy" | "terms" }) {
  const { history } = useRouter();
  /** Back to where the text was opened from, such as a sign-in that still knows where somebody was going. */
  const back = (e: MouseEvent) => {
    if (!history.canGoBack() || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    history.back();
  };
  return (
    <main className="prose">
      <Link to="/" className="back" style={{ justifySelf: "start" }} onClick={back}><ChevronLeft className="i" aria-hidden="true" />Nora</Link>
      <h1>{t(page === "privacy" ? "legal.privacy" : "legal.terms")}</h1>
      <p className="small soft">{t("legal.changed", { date: written().format(CHANGED) })}</p>
      {PARTS[page].map(([h, p]) => (
        <section key={h}>
          <h2>{t(h)}</h2>
          <p>{t(p)}</p>
        </section>
      ))}
    </main>
  );
}

/** The ways to both texts, at the foot of a page. `apart`: each in a tab of its own, for a page that would lose what was begun there. */
export function LegalLinks({ apart = false }: { apart?: boolean }) {
  const way = (page: "privacy" | "terms") => <Link to={`/${page}`} {...(apart && { target: "_blank", rel: "noopener" })}>{t(`legal.${page}`)}{apart && <span className="sr">{`, ${t("nav.newTab")}`}</span>}</Link>;
  return <p className="small soft legal">{way("privacy")} · {way("terms")}</p>;
}
