import type { Schemas } from "../api/client";
import { t } from "../i18n";
import { Avatar, nameOf } from "./people";

/** The faces of whom a list is about. One that is pressed leaves only their rows, and pressed again it leaves all of them. */
export function FacePick({ faces, who, pick, label }: { faces: Schemas["PersonRef"][]; who: string | undefined; pick: (who: string | null) => void; label: string }) {
  if (faces.length < 2) return null;
  return (
    <div className="facepick" role="group" aria-label={label}>
      {faces.map((p) => <button key={p.id} aria-pressed={who === p.id} aria-label={t("graph.only", { name: nameOf(p) })} title={nameOf(p)} onClick={() => pick(who === p.id ? null : p.id)}><Avatar person={p} /></button>)}
    </div>
  );
}
