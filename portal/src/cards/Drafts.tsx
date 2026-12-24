// The words that Nora would say in a room for the person, where no card of hers holds them.
import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useRef } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import type { PortalLine } from "../api/messages";
import { t } from "../i18n";
import { useNow } from "../now";
import { failing } from "../people/parts";
import { ReadNotice } from "../threads/ReadNotice";
import { DraftWords } from "./DraftWords";

type Draft = Schemas["DraftItem"];
const waits = ({ state, until }: Draft, now: string) => state === "waiting" && Date.parse(until) > Date.parse(now);

/** Those asked for in one line of the conversation, with what became of them. */
export function DraftsFor({ line }: { line: string }) {
  const { data, dataUpdatedAt } = useQuery(q.drafts);
  return data?.payload?.items.filter((d) => d.message === line).map((d) => <div className="card" key={d.id}><DraftWords id={d.id} known={d} knownAt={dataUpdatedAt} /></div>);
}

/** No words wait for a yes longer than this. */
const DAY = 86_400_000;
/** Says once that they cannot be read, and only where some may wait: she answered last, within the time that they do. */
export function DraftsUnread({ lines }: { lines: PortalLine[] | undefined }) {
  const { error } = useQuery(q.drafts), last = lines?.at(-1), now = useNow();
  return last?.from === "nora" && Date.parse(last.at) > now - DAY && <ReadNotice error={failing(error)} what={t("read.drafts")} />;
}

/** Those that still wait and were asked for in another chat, so that no line of the conversation holds them. One that was seen waiting stays with what became of it, for as long as the page does. */
export function WaitingDrafts({ drafts }: { drafts: UseQueryResult<Schemas["drafts.list"]> }) {
  const { data, error, dataUpdatedAt } = drafts, seen = useRef(new Set<string>());
  for (const d of data?.payload?.items ?? []) if (d.message === null && waits(d, data!.when)) seen.current.add(d.id);
  const shown = data?.payload?.items.filter((d) => seen.current.has(d.id)) ?? [];
  if (!shown.length) return <ReadNotice error={failing(error)} what={t("read.drafts")} />;
  return (
    <section className="blk drafts">
      <h2>{t("draft.waiting")}</h2>
      {shown.map((d) => <div className="card" key={d.id}><DraftWords id={d.id} known={d} knownAt={dataUpdatedAt} listed /></div>)}
    </section>
  );
}
