import type { Connection, Step } from "../api/panel";
import { t } from "../i18n";
import { yet, type HealthPart, type HerState } from "../status/vitals";
import { saying, sentences } from "../status/words";
import { answers, halted } from "./connected";
import { nameOfWay } from "./Connections";
import { needs, well } from "./parts";
import { p, pn } from "./words";

/** What was read, each null while it could not be. What no route serves is no fault: whoever asks gives it as if there were none of it. */
export type Known = {
  /** Whether she can answer people, as Status has it, and "unserved" where nothing tells. */
  her: HerState | "unserved" | null;
  parts: HealthPart[] | null;
  /** `theirs`: whether the connections are for them to see. Where they are not, nothing is said of them. */
  ways: Connection[] | null; theirs: boolean;
  steps: Step[] | null;
  /** Whether some of it is older than the last try to read it. */
  old: boolean;
};
/** How she is. `mark` is what it weighs: that all is well, that something is wrong, slow or on its way, open or not known. The rows are all that needs somebody, and `says` counts them. It is null where nothing tells whether she can answer. `none`: nobody has chosen a model for her, which is in no row. */
export type How = { mark: "ok" | "bad" | "slow" | "open" | "unknown"; says: string | null; none: boolean; down: HealthPart[]; out: Connection[]; left: Step[] };

/** Whether she can answer nobody without it, though somebody may have put it aside. */
const lacks = ({ id, state }: Step) => (id === "model" || id === "group") && state !== "done";

/** How she is in one sentence, and whatever needs somebody. What stands first here is what is said, and that nothing needs anybody only where all of it was read. */
export function howSheIs({ her, parts, ways, theirs, steps, old }: Known): How {
  const all = ways ?? [], out = all.filter((c) => needs(c.state) || c.state === "not_working" || c.state === "partly" || halted(c)), left = (steps ?? []).filter((s) => s.state === "open" || lacks(s));
  // What is told of its part while one is being tried is of before that, so here too it is on its way and not down.
  const by = (x: HealthPart, some: Connection[]) => some.some((c) => c.health_part === x.id), tried = all.filter((c) => c.state === "connecting"), none = !!parts?.some((x) => x.reason === "no_model");
  const down = (parts ?? []).filter((x) => x.state === "unavailable" && x.reason !== "no_model" && !by(x, tried) && !by(x, out) && !(x.id === "model" && left.some((s) => s.id === "model")));
  const how = (mark: How["mark"], says: string | null): How => ({ mark, says, none, down, out, left }), still = (c: Connection) => p(`overview.${c.state as "connecting" | "unknown"}`, { name: nameOfWay(c) });
  if (her === "silent") return how("bad", p("how.silent"));
  if (none) return how("bad", sentences([p("how.notYet"), t("status.reason.no_model")]));
  // Her model's provider tells why, where there is one. Else it comes before that anything is down: without these there is nothing yet that could be.
  const dead = (c: Connection) => needs(c.state) || c.state === "not_working" || halted(c), mute = out.some((c) => answers(c) && dead(c));
  if (!mute && left.some(lacks)) return how("open", sentences([p("how.notYet"), p("how.left")]));
  if (her === "unavailable" || mute) return how("bad", sentences([p("how.down"), ...tried.filter(answers).map(still)]));
  if (her === "unserved") return how("unknown", null);
  if (her !== "awake" && her !== "fresh") return how("unknown", p("how.unknown"));
  const chats = ways ? all.filter((c) => c.kind === "chat" && c.state !== "not_set_up" && c.state !== "paused").map((c) => !dead(c)) : (parts ?? []).filter((x) => x.id.startsWith("platform.")).map((x) => x.state !== "unavailable");
  if (chats.length && !chats.some(Boolean)) return how("bad", p("how.noChat"));
  const count = down.length + out.length + (left.length ? 1 : 0);
  if (down.length + out.length) return how("bad", pn(her === "fresh" ? "how.freshNeeds" : "how.needs", count));
  // After a start whether she answers shows with the first message. That is no fault, and hides none.
  const fresh = her === "fresh", first = p(fresh ? "how.fresh" : "how.answers"), shown = (parts ?? []).filter((x) => !yet(x) && !by(x, all.filter((c) => !well(c.state))));
  if (old || !parts || !steps || (theirs && !ways)) return how("unknown", sentences([first, p("how.unread")]));
  // What is slow, on its way or not known needs nobody, so it is named here and has no row.
  const halts = [...(shown.some((x) => x.state !== "ok") ? saying(shown) : []), ...all.filter((c) => !well(c.state)).map(still)];
  if (halts.length) {
    const unsure = shown.every((x) => x.state === "ok" || x.state === "unknown") && all.every((c) => well(c.state) || c.state === "unknown");
    return how(unsure ? "unknown" : "slow", sentences([first, ...halts]));
  }
  if (left.length) return how("open", sentences([first, p("how.left")]));
  return fresh ? how("open", first) : how("ok", p(theirs ? "how.well" : "how.wellSeen"));
}
