import { useEffect } from "react";
import { store } from "../shell/store";
import { useUnits, type Unit } from "./data";

/** Which of their groups is shown, for as long as this visit lasts. Threads, music and the menu all go by it. */
export const group = store<string | null>(null);

/** The one of these groups that is shown: the one a page `asked` for, else the one they were at last, else their first. */
export function pick(units: Unit[], asked: string | null | undefined, last: string | null): Unit | undefined {
  return units.find((u) => u.id === asked) ?? units.find((u) => u.id === last) ?? units[0];
}

/** Their groups, and the one a page shows, which every other page then shows too. */
export function useGroup(asked?: string | null) {
  const all = useUnits(), last = group.use(), unit = pick(all.units, asked, last);
  useEffect(() => { if (unit) group.set(unit.id); }, [unit?.id]);
  return { ...all, unit };
}
