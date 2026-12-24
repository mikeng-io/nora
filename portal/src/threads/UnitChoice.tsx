import { Link } from "@tanstack/react-router";
import { listed, t } from "../i18n";
import { groupName } from "./called";
import type { Unit } from "./data";

/** Which of their groups a page shows, for whoever is in more than one. */
export function UnitChoice({ to, units, current }: { to: "/" | "/music" | "/pictures"; units: Unit[]; current: Unit | undefined }) {
  return (
    <nav className="groups" aria-label={t("nav.group")}>
      {units.map((u) => (
        <Link key={u.id} to={to} search={{ unit: u.id }} title={u.rooms.length > 2 ? listed(u.rooms) : undefined} aria-current={u.id === current?.id || undefined}>
          {groupName(u) || t("threads.ownUnit")}
        </Link>
      ))}
    </nav>
  );
}
