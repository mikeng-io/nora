// The conversation's lines, given to assistant-ui: what is recorded, then what still waits on this
// device. It draws, scrolls, points and quotes; what is said and kept stays with ./unsent.
import { useExternalStoreRuntime, type AppendMessage, type ThreadMessageLike } from "@assistant-ui/react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { live } from "../api/changes";
import { SignedOut } from "../api/client";
import { sampled } from "../api/demo";
import { LONGEST, send, type PortalLine } from "../api/messages";
import type { Act, AskedAbout } from "../api/proposed";
import { q } from "../api/queries";
import { t, tn } from "../i18n";
import { askAgain } from "../shell/session";
import { dayLabel, hourMinute } from "../time";
import { stir } from "../thread/mood";
import { shown } from "./lines";
import { talk } from "./state";
import { drop, refuse, say, took, type, unsent, type Waiting } from "./unsent";

/** What a line carries beside its words: its day when it is the first of one, when it was said, whether she refused it, whether it came while the page was open, and whether it stood here already as something sent. */
export type Beside = { day: string | null; when: string; about: AskedAbout | null; refused: boolean; fresh?: boolean; settled?: boolean };
type Entry = { line: PortalLine | Waiting; beside: Beside };

const asMessage = ({ line, beside }: Entry): ThreadMessageLike => {
  const quote = line.quote && { text: line.quote.text || t("talk.quoteKept"), messageId: line.quote.line };
  const card = "card" in line && line.card ? [{ type: "data" as const, name: "card", data: line.card }] : [];
  return {
    id: line.id,
    role: "from" in line && line.from === "nora" ? "assistant" : "user",
    content: [{ type: "text", text: line.text || ("files" in line && line.files ? tn("talk.files", line.files) : "") }, ...card],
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

/** `waits` while nothing can be sent: there is no way to Nora, or she has yet to say who is here. */
export function useConversation(waits: boolean) {
  const told = live.use();
  const latest = useQuery({ ...q.portalLines, refetchInterval: sampled || told ? false : 15_000 });
  const first = latest.data?.payload?.lines[0]?.id;
  // Lines already said never change, so they are read once, back from the first one here.
  const before = useInfiniteQuery({ ...q.portalEarlier(first ?? "", latest.data?.payload?.before ?? null), enabled: false });
  const written = unsent.use().waiting;
  const recorded = useMemo(
    () => [...(before.data?.pages ?? [])].reverse().concat(latest.data ?? []).flatMap((page) => page.payload?.lines ?? []),
    [before.data, latest.data],
  );
  useSending(waits);
  useEffect(() => {
    const done = shown(written, recorded, latest.dataUpdatedAt);
    if (done.length) drop(...done);
  }, [written, recorded, latest.dataUpdatedAt]);

  // Her rosette answers with her: a line that arrives while the page is open, not those it opened with.
  const hers = latest.data?.payload?.lines.findLast((l) => l.from === "nora")?.id;
  const heard = useRef<string | undefined>(undefined);
  const [arrived, setArrived] = useState<string | null>(null);
  useEffect(() => {
    if (heard.current && hers && heard.current !== hers) { stir("spoke"); setArrived(hers); }
    heard.current = hers ?? heard.current;
  }, [hers]);

  // What was sent from here is on screen already, so its line takes its place without arriving again.
  const own = useRef(new Set<string>());
  for (const w of written) if (w.line) own.current.add(w.line);

  const entries = useMemo(() => {
    const ids = new Set(recorded.map((l) => l.id));
    let last: string | null = null;
    return [
      ...recorded.map((line): Entry => {
        const day = dayLabel(Date.parse(line.at));
        const opens = day !== last;
        last = day;
        return { line, beside: { day: opens ? day : null, when: hourMinute(Date.parse(line.at)), about: line.about, refused: false, fresh: line.id === arrived, settled: own.current.has(line.id) } };
      }),
      ...written.filter((w) => !ids.has(w.line ?? w.id)).map((line): Entry => ({
        line, beside: { day: null, when: t(line.refused ? "talk.refused" : waits ? "talk.waiting" : "talk.sending"), about: line.about, refused: !!line.refused },
      })),
    ];
  }, [recorded, written, waits, arrived]);

  // Counted as Nora counts them: by character, without the space around them.
  const over = [...unsent.use().draft.trim()].length - LONGEST;
  const runtime = useExternalStoreRuntime<Entry>({
    isSendDisabled: over > 0,
    messages: entries,
    convertMessage: asMessage,
    onNew: take,
    hasEarlier: before.data ? before.hasNextPage : !!latest.data?.payload?.before,
    onLoadEarlier: async () => void (await before.fetchNextPage()),
  });

  // What is typed is kept on the device as it is typed, and comes back when its writer does.
  useEffect(() => {
    const box = runtime.thread.composer;
    const show = () => { if (box.getState().text !== unsent.get().draft) box.setText(unsent.get().draft); };
    const keep = () => {
      if (box.getState().text === unsent.get().draft) return;
      type(box.getState().text);
      stir("typed");
    };
    show();
    const off = [unsent.subscribe(show), box.subscribe(keep)];
    return () => off.forEach((stop) => stop());
  }, [runtime]);

  return { runtime, over, unavailable: latest.isError || before.isError };
}

/** Sends what waits, oldest first, as soon as it can go. Sent again after a page was closed on it, it is still one message. */
function useSending(waits: boolean) {
  const client = useQueryClient();
  const { who, waiting } = unsent.use();
  const next = waiting.find((w) => !w.sent && !w.refused);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (waits || !next || who === null) return;
    let again: ReturnType<typeof setTimeout>;
    let over = false;
    void send(who, next).catch((e): Act & { line?: string } => {
      // Somebody else is signed in by now, or nobody: it stays with its writer.
      if (e instanceof SignedOut) { over = true; askAgain(); }
      return { outcome: "unavailable" };
    }).then(({ outcome, line }) => {
      // Its writer may have left meanwhile. Then nothing here bears its id, and the answer changes nothing.
      if (outcome === "unavailable") { if (!over) again = setTimeout(() => setAttempt((n) => n + 1), 5000); }
      else if (outcome === "complete") { took(next.id, line); void client.invalidateQueries({ queryKey: q.portalLines.queryKey }); }
      else refuse(next.id);
    });
    return () => { over = true; clearTimeout(again); };
  }, [waits, who, next?.id, attempt]); // eslint-disable-line react-hooks/exhaustive-deps
}
