import { useQueryClient } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { change, type Came, type Told } from "../api/change";
import type { Asked } from "../api/panel";
import { withProof } from "../shell/proof";
import { useActHere } from "../you/keyboard";
import { p, type Word } from "./words";

/** Why Nora did not do it, where that is the same wherever it was asked. */
const WHY: Partial<Record<string, Word>> = {
  at_host: "why.at_host", stale_revision: "why.stale_revision", not_allowed: "why.not_allowed", no_such_setting: "why.gone", no_such_resource: "why.gone", no_such_price: "why.gone", operation_conflict: "why.stale_revision", lapsed: "why.lapsed", waiting: "why.waiting", not_carried_out: "why.not_carried_out",
};
/** How long it takes at most until what is written down is in force and can be read, as a rule. */
const SETTLES_MS = 4_000;
/** How long a form keeps what was typed once it is done, at most, until the page has read it: else what was there before would come back for a moment. */
const READ_MS = 1_500;
export type Refused = Told & { reason: string };

/** Changes something of Nora's after fresh proof, says what she said against it, and reads all of it again whatever the answer was. `own` says a reason better where a page can, or takes it on itself with `null`.
    One that she has only taken note of is said to be on its way until it has ended, and never to be done before. `drafts`: it is a form that shows what is meant in place of what holds, and is done with it once that is read. */
export function useChange(own: (refused: Refused) => ReactNode | undefined = () => undefined, drafts = false) {
  const client = useQueryClient(), { act, busy, failure, forget } = useActHere(), [refused, setRefused] = useState<ReactNode>(null), [noted, setNoted] = useState(false), [stored, setStored] = useState(false), left = useRef<AbortController | null>(null);
  // Whoever leaves the page no longer asks after it. It is done or not all the same, and read anew when they come back.
  useEffect(() => () => left.current?.abort(), []);
  const ask = async (asked: Parameters<typeof change>[1], by?: string): Promise<Came | null> => {
    let came: Came | null = null, read = false;
    const readAnew = () => client.invalidateQueries({ queryKey: ["managed"] });
    const { signal } = (left.current = new AbortController());
    setRefused(null);
    setStored(false);
    await act(async (person) => {
      came = await withProof(() => change(person, asked, { noted: () => setNoted(true), signal }, by));
      const { reason, payload, outcome } = came as Came;
      if (drafts && outcome === "complete" && !reason) { read = true; await Promise.race([readAnew(), new Promise((go) => setTimeout(go, READ_MS))]); /* What was read is drawn a turn later. */ await new Promise((go) => setTimeout(go)); return came; }
      // It is written down and she finishes it herself, so there is nothing to be done again.
      if (outcome === "incomplete" && by) { setStored(true); setTimeout(() => void readAnew(), SETTLES_MS); return { outcome: "complete" }; }
      if (!reason || (came.outcome !== "rejected" && reason !== "not_carried_out")) return came;
      // It is said to be shown as it is now, so that is read first.
      if (reason === "stale_revision") await readAnew();
      const said = own({ ...payload, reason });
      const text = said === undefined ? WHY[reason] && p(WHY[reason]) : said;
      if (text === undefined) return came;
      setRefused(text);
      // It is said here, and not once more in general words.
      return { outcome: "denied", reason: "left" };
    }).finally(() => { setNoted(false); if (!read) void readAnew(); });
    return came;
  };
  const says = noted ? <p className="small cp-noted" role="status"><LoaderCircle className="i" aria-hidden="true" />{p("do.noted")}</p> : stored ? <p className="small soft" role="status">{p("do.finishing")}</p> : refused ? <p className="small danger" role="alert">{refused}</p> : failure;
  return { ask, busy, /** Whether one is on its way. */ noted, /** Forgets what was said of the last one. */ forget: () => { setRefused(null); forget(); }, /** What is to be said of it: that it is on its way, or why it was not done. */ says };
}
export type { Asked };
