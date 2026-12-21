// The conversation's lines, given to assistant-ui: what is recorded, then what still waits on this
// device. It draws, scrolls, points and quotes; what is said and kept stays with ./unsent.
import { useExternalStoreRuntime, type AppendMessage, type ThreadMessageLike } from "@assistant-ui/react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { proposed, type AskedAbout, type PortalLine } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { dayLabel, hourMinute } from "../time";
import { talk } from "./state";
import { say, unsent, type Waiting } from "./unsent";

/** What a line carries beside its words: its day when it is the first of one, and when it was said. */
export type Beside = { day: string | null; when: string; about: AskedAbout | null };
type Entry = { line: PortalLine | Waiting; beside: Beside };

const asMessage = ({ line, beside }: Entry): ThreadMessageLike => {
  const quote = line.quote && { text: line.quote.text || t("talk.quoteKept"), messageId: line.quote.line };
  const card = "card" in line && line.card ? [{ type: "data" as const, name: "card", data: line.card }] : [];
  return {
    id: line.id,
    role: "from" in line && line.from === "nora" ? "assistant" : "user",
    content: [{ type: "text", text: line.text }, ...card],
    metadata: { custom: { ...beside, ...(quote && { quote }) } },
  };
};

const take = async (message: AppendMessage) => {
  const text = message.content.map((part) => (part.type === "text" ? part.text : "")).join("").trim();
  if (!text) return;
  const quote = message.metadata.custom.quote as { text: string; messageId: string } | undefined;
  say(text, talk.about.get(), quote ? { line: quote.messageId, text: quote.text } : null);
  talk.about.set(null);
};

export function useConversation(offline: boolean) {
  const read = useInfiniteQuery(q.portalLines);
  const written = unsent.use().waiting;
  const refused = useSending(offline);

  const entries = useMemo(() => {
    const recorded = [...(read.data?.pages ?? [])].reverse().flatMap((page) => page.payload?.lines ?? []);
    const ids = new Set(recorded.map((l) => l.id));
    let last: string | null = null;
    return [
      ...recorded.map((line): Entry => {
        const day = dayLabel(Date.parse(line.at));
        const first = day !== last;
        last = day;
        return { line, beside: { day: first ? day : null, when: hourMinute(Date.parse(line.at)), about: line.about } };
      }),
      ...written.filter((w) => !ids.has(w.id)).map((line): Entry => ({ line, beside: { day: null, when: t(offline ? "talk.waiting" : "talk.sending"), about: line.about } })),
    ];
  }, [read.data, written, offline]);

  const runtime = useExternalStoreRuntime<Entry>({
    messages: entries,
    convertMessage: asMessage,
    onNew: take,
    hasEarlier: read.hasNextPage,
    onLoadEarlier: async () => void (await read.fetchNextPage()),
  });

  // What is typed is kept on the device as it is typed, and comes back when its writer does.
  useEffect(() => {
    const box = runtime.thread.composer;
    const show = () => { if (box.getState().text !== unsent.get().draft) box.setText(unsent.get().draft); };
    const keep = () => {
      const draft = box.getState().text;
      if (draft !== unsent.get().draft) unsent.set({ ...unsent.get(), draft });
    };
    show();
    const off = [unsent.subscribe(show), box.subscribe(keep)];
    return () => off.forEach((stop) => stop());
  }, [runtime]);

  return { runtime, refused, unavailable: read.isError };
}

/** Sends what waits, oldest first, as soon as Nora can be reached. Says so when she would not take one. */
function useSending(offline: boolean): boolean {
  const next = unsent.use().waiting.find((w) => !w.sent);
  const [attempt, setAttempt] = useState(0);
  const [refused, setRefused] = useState(false);
  useEffect(() => {
    if (offline || !next) return;
    let again: ReturnType<typeof setTimeout>;
    void proposed.sendMessage(next).then((act) => {
      if (act.outcome === "unavailable") return void (again = setTimeout(() => setAttempt((n) => n + 1), 5000));
      const u = unsent.get();
      const taken = act.outcome === "complete";
      setRefused(!taken);
      unsent.set(taken
        ? { ...u, waiting: u.waiting.map((w) => (w.id === next.id ? { ...w, sent: true } : w)) }
        : { draft: u.draft || next.text, waiting: u.waiting.filter((w) => w.id !== next.id) });
    });
    return () => clearTimeout(again);
  }, [offline, next?.id, attempt]); // eslint-disable-line react-hooks/exhaustive-deps
  return refused;
}
