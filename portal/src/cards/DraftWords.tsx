// The words that Nora would say in a room, and the yes they wait for. Threads shows them on the first page, so they stand apart from the
// other records of a card (./records.tsx), which bring all that draws a card with them.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CircleAlert, CircleHelp, Clock, Send } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { t } from "../i18n";
import { useNow } from "../now";
import { useAct } from "../shell/act";
import { platformName } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { clock } from "../time";
import { inRoom, Missing } from "./OfferChips";

type DraftItem = Schemas["DraftItem"];
const STANDS = { approved: Send, sent: Check, lapsed: Clock, refused: CircleAlert, uncertain: CircleHelp };

/** What became of a draft, or null while it still takes a yes. Nora may not have said yet that its time is over. */
function became({ state, reason, until }: DraftItem, now: number) {
  if (state !== "waiting") return { state, says: t(`draft.${reason ?? state}`) };
  return Date.parse(until) <= now ? { state: "lapsed" as const, says: t("draft.expired") } : null;
}

/** The exact words for a room, beginning with what a list said of them. Where it is `listed` with the others that wait, newer words stand there already. */
export function DraftWords({ id, known, knownAt, listed = false }: { id: string; known?: DraftItem; knownAt?: number; listed?: boolean }) {
  const given: Schemas["drafts.item"] | undefined = known && { outcome: "ok", when: "", from: { source: "graph.drafts", complete: true }, scope: null, trace: null, payload: known };
  const read = useQuery({ ...q.draft(id), initialData: given, initialDataUpdatedAt: knownAt }), client = useQueryClient(), now = useNow(), roomName = useRoomName();
  const { act, busy, failure } = useAct({ no_speaking: "act.noSpeaking", no_such_draft: "card.gone", draft_not_waiting: "draft.notWaiting" });
  const [pressed, setPressed] = useState(false);
  const draft = read.data?.payload, end = draft && became(draft, now);
  // The button that had the keyboard goes once it was pressed.
  const said = useRef<HTMLParagraphElement>(null), owed = useRef(false);
  useEffect(() => { if (end && owed.current) { owed.current = false; said.current!.focus(); } }, [end?.state]);
  if (!draft) return <Missing error={read.error} answered={!!read.data} what={t("read.words")} />;
  const send = async () => {
    if (busy) return;
    // What became of it may be read before this answer is here.
    owed.current = true;
    setPressed(true);
    await act(async (person) => {
      const { payload, ...done } = await submit("/v1/intake/operations", person, { kind: "approval", subject: id });
      // She says how it stands now, so the button does not come back until it is read again.
      const state = payload?.kind === "approval" ? payload.state : null;
      if (state) client.setQueryData(q.draft(id).queryKey, (was) => was?.payload ? { ...was, payload: { ...was.payload, state } } : was);
      else owed.current = false;
      return inRoom(done);
    });
    void client.invalidateQueries({ queryKey: ["draft"] });
  };
  const Mark = end && STANDS[end.state];
  return (
    <>
      <p className="small soft">{draft.room ? t("talk.draftTo", { room: roomName(draft.room, true), platform: platformName(draft.platform ?? "") }) : t("draft.toUnseen")}</p>
      {draft.text === null ? <p>{t("draft.unsayable")}</p> : <blockquote><b>{draft.said_as}</b>: {draft.text}</blockquote>}
      <p ref={said} role="status" tabIndex={-1} className={end ? `st ${end.state}` : "small soft"} hidden={!end && draft.text === null}>
        {Mark && <Mark className="i" aria-hidden="true" />}<span className="swap" key={end?.state}>{end ? end.says : t("draft.until", { time: clock(draft.until) })}</span>
      </p>
      {!end && draft.text !== null && (
        <button type="button" className="b pri" aria-disabled={busy} onClick={() => void send()}>
          {t(busy ? "talk.sending" : "talk.draftSend")}
        </button>
      )}
      {!(pressed && end) && failure}
      {pressed && !listed && draft.reason === "replaced" && draft.room && <Newer room={draft.room.id} than={id} />}
    </>
  );
}

/** The words that took the place of those somebody wanted to send: nothing went out, and these need a yes of their own. */
function Newer({ room, than }: { room: string; than: string }) {
  const read = useQuery(q.drafts), draft = read.data?.payload?.items.find((d) => d.id !== than && d.state === "waiting" && d.room?.id === room);
  if (!draft) return read.error ? <Missing error={read.error} answered={false} what={t("read.words")} /> : null;
  return <><b>{t("draft.newer")}</b><DraftWords id={draft.id} /></>;
}
