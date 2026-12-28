// How each part of Nora and what is wrong with it is said.
import { t, tn } from "../i18n";
import { list, platformName } from "../shell/people";
import { faults, yet, type HealthPart } from "./vitals";

/** The parts that this page has words for. One that it does not know yet goes by its id. */
const KNOWN = ["messages", "voice", "transcription", "model", "reflection", "positions", "activity", "social", "files", "computer", "sign_in"] as const;
export type Known = (typeof KNOWN)[number];
export const known = (id: string): id is Known => (KNOWN as readonly string[]).includes(id);
/** The platform a part carries, if it is one. */
export const platformOf = (id: string) => (id.startsWith("platform.") ? id.slice(9) : null);
export const nameOf = ({ id }: Pick<HealthPart, "id">) => { const on = platformOf(id); return on ? platformName(on) : known(id) ? t(`status.part.${id}`) : id; };

/** What it means for people that a part is as it is. */
export function meaning({ id, state, reason }: Pick<HealthPart, "id" | "state" | "reason">): string {
  const name = nameOf({ id });
  if (state === "ok") return "";
  if (reason === "not_asked") return t("status.means.yet");
  if (state === "unknown") return t("status.means.unknown");
  const says = platformOf(id) ? t(`status.means.platform.${state}`, { name }) : state === "degraded" ? t("status.means.slow") : t(known(id) ? `status.means.${id}` : "status.means.other");
  return sentences([says, reason && t(id === "model" && reason === "refused" ? "status.reason.turnedAway" : `status.reason.${reason}`)]);
}

export const sentences = (all: (string | number | null | false | undefined)[]) => all.filter(Boolean).join(t("join.sentences"));
/** Several parts in one sentence. After the first, one that is no platform is no name and begins small. */
const named = (all: HealthPart[]) => list().format(all.map((p, i) => (i && !platformOf(p.id) ? nameOf(p).replace(/^\p{Lu}(?=\p{Ll})/u, (c) => c.toLowerCase()) : nameOf(p))));
/** What is wrong, one sentence for each kind of trouble, the worst first; or that nothing is. What has yet to show comes after it, for it is no trouble. */
export function saying(parts: HealthPart[]): [first: string, ...string[]] {
  const open = parts.some(yet) ? [t("status.yet")] : [], [first, ...more] = faults(parts).map((f) => (f.parts.length === parts.length && parts.length > 1 ? t(`status.head.all.${f.stand}`) : tn(`status.head.${f.stand}`, f.parts.length, { names: named(f.parts) })));
  return first === undefined ? [t(open.length ? "status.head.yet" : "status.head.ok"), ...open] : [first, ...more, ...open];
}
