import { t } from "../i18n";
import { list } from "../shell/people";
import { ReadNotice } from "../threads/ReadNotice";
import { useReach, type Week } from "./data";
import { signal, usePeople } from "./signal";

const FAILED = { places: "read.places", events: "read.events", day: "read.theDay", dayPart: "read.partOfDay" } as const;

const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
/** Where the page is one sheet over the map, a row that turns the map brings it back into sight. */
export const toMap = (from: Element | null) => from?.closest(".deck")?.scrollTo({ top: 0, behavior: still() ? "auto" : "smooth" });

export const failedOf = (week: Week, days: readonly number[]) => week.failed.filter((f) => f.day === undefined || days.includes(f.day));

/** One notice for all that cannot be read of what is shown, which one press asks for again. */
export function Unread({ week, days }: { week: Week; days: readonly number[] }) {
  const { people, error } = usePeople(), reach = useReach();
  const failed = failedOf(week, days);
  // To ask for it again would change nothing.
  if (failed.length === 1 && failed[0]!.what === "day" && failed[0]!.day! < (reach ?? -Infinity)) return <p className="soft dayword">{t("circle.dayGone")}</p>;
  const what = [...new Set([...(error && !people ? ["read.whereabouts" as const] : []), ...failed.map((f) => (f.day !== undefined && days.length > 1 ? "read.fewDays" : FAILED[f.what]))])];
  return what.length > 0 && <ReadNotice error={error && !people ? error : failed[0]?.error} what={t(what.length > 1 ? "read.map" : what[0]!)} />;
}

/** That a day came only in part. Where a read of it failed, the notice says so already; and today, where somebody's phone has no signal, it is said of them alone. */
export const Partly = ({ week, day }: { week: Week; day: number }) => {
  const quiet = day === 0 && [...signal.use().heard.values()].some((h) => h.stale);
  return week.day(day).part === "partly" && !quiet && !failedOf(week, [day]).some((f) => f.day === day) && <p className="soft dayword">{t("circle.dayPartly")}</p>;
};

/** One line for all of the map that no route serves yet. */
export function UnservedMapParts({ week }: { week: Week }) {
  const missing = [week.day(0).part === "unserved" && t("circle.pastDays"), week.places === "unserved" && t("circle.thePlaces"), week.coming === "unserved" && t("circle.thePlans")].filter((x): x is string => !!x);
  const what = list().format(missing);
  return missing.length > 0 && <p className="small soft notyet">{t("read.unserved", { what: what.charAt(0).toUpperCase() + what.slice(1) })}</p>;
}
