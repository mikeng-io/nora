import { Link } from "@tanstack/react-router";
import { listed, t } from "../i18n";
import type { Unit } from "./data";

/** Which of their groups a page shows, for whoever is in more than one. */
export function UnitChoice({ to, units, current }: { to: "/" | "/music" | "/pictures"; units: Unit[]; current: Unit | undefined }) {
  return (
    <nav className="meta" aria-label={t("nav.group")}>
      {units.map((u) => (
        <Link key={u.id} to={to} search={{ unit: u.id }} className="tag" aria-current={u.id === current?.id ? "page" : undefined}>
          {listed(u.rooms) || t("threads.ownUnit")}
        </Link>
      ))}
    </nav>
  );
}
