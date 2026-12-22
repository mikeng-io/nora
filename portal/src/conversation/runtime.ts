// The conversation's lines, given to assistant-ui: what is recorded, then what still waits on this
// device. It draws, scrolls, points and quotes; what is said and kept stays with ./unsent.
import { useExternalStoreRuntime, type AppendMessage, type ThreadMessageLike } from "@assistant-ui/react";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { live } from "../api/changes";
import { SignedOut } from "../api/client";
import { sampled } from "../api/demo";
import { LONGEST, pickedAgain, send, type PortalLine } from "../api/messages";
import type { Act, AskedAbout } from "../api/proposed";
import { q } from "../api/queries";
import { t, tn } from "../i18n";
import { askAgain } from "../shell/session";
import { dayLabel, hourMinute } from "../time";
import { stir } from "../thread/mood";
import { answered, answering, shown } from "./lines";
import { talk } from "./state";
import { drop, oldest, refuse, say, took, type, unsent, type Waiting } from "./unsent";

/** What a line carries beside its words: its day when it is the first of one, when it was said, whether she refused it, whether it came while the page was open, and whether it stood here already as something sent. */
export type Beside = { day: string | null; when: string; about: AskedAbout | null; refused: boolean; fresh?: boolean; settled?: boolean; /** Whether she said something in it: only words can be answered. */ words?: boolean; /** No answer to it will come. */ ended?: boolean; /** Says it to her again, where it is the last thing said. */ again?: () => void };
type Entry = { line: PortalLine | Waiting; beside: Beside; quote: { text: string; messageId: string } | null };

const asMessage = ({ line, beside, quote }: Entry): ThreadMessageLike => {
  const card = "card" in line && line.card ? [{ type: "data" as const, name: "card", data: line.card }] : [];
  return {
    id: line.id,
    role: "from" in line && line.from === "nora" ? "assistant" : "user",
    content: [{ type: "text", text: [line.text, "files" in line && line.files && tn("talk.files", line.files)].filter(Boolean).join("\n") }, ...card],
    metadata: { custom: { ...beside, ...(quote && { quote }) } },
  };
};

const take = async (message: AppendMessage, lines: PortalLine[]) => {
  const text = message.content.map((part) => (part.type === "text" ? part.text : "")).join("").trim();
  if (!text) return;
  const quote = message.metadata.custom.quote as { text: string; messageId: string } | undefined;
  say(text, talk.about.get(), quote ? answering({ line: quote.messageId, part: quote.text }, lines) : null);
  talk.about.set(null);
};

/** `waits` while nothing can be sent: there is no way to Nora, or she has yet to say who is here. */
export function useConversation(waits: boolean) {
  const told = live.use();
  const room = useInfiniteQuery({ ...q.portalLines, refetchInterval: sampled || told ? false : 15_000 });
  const written = unsent.use().waiting;
  const recorded = useMemo(() => [...(room.data?.pages ?? [])].reverse().flatMap((page) => page.payload?.lines ?? []), [room.data]);
  useSending(waits);
  useEffect(() => {
    const done = shown(written, recorded, room.dataUpdatedAt);
    if (done.length) drop(...done);
  }, [written, recorded, room.dataUpdatedAt]);

  // It takes the place of a read that was under way, which may have been for something new.
  const readOn = async () => {
    const cut = room.isRefetching;
    await room.fetchNextPage();
    if (cut) void room.refetch();
  };
  // As many pages are read again as before, so new lines push the oldest out: where the person had gone back, it reads on until it is there again.
  const reached = useRef(Infinity);
  useEffect(() => {
    const first = recorded[0] && room.data!.pages.length > 1 ? Date.parse(recorded[0].at) : null;
    if (first !== null && first > reached.current && room.hasNextPage) void readOn();
    reached.current = first === null ? Infinity : Math.min(first, reached.current);
  }, [recorded]); // eslint-disable-line react-hooks/exhaustive-deps

  // Her rosette answers with her: a line that arrives while the page is open, not those it opened with.
  const hers = recorded.findLast((l) => l.from === "nora")?.id;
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
    const quote = ({ answers }: PortalLine | Waiting) => answers && { text: answered(answers, recorded) || t("talk.quoteKept"), messageId: answers.line };
    let last: string | null = null;
    return [
      ...recorded.map((line): Entry => {
        const day = dayLabel(Date.parse(line.at));
        const opens = day !== last;
        last = day;
        const ended = line.answer === "ended";
        // Asked again it must be the same, and picked words of hers can only be found where her line was read.
        const same = !line.answers?.part || ids.has(line.answers.line);
        const again = ended && line.text && same && line === recorded.at(-1) && !written.length ? () => say(line.text, line.about, line.answers && answering(line.answers, recorded)) : undefined;
        return { line, quote: quote(line), beside: { ended, again, day: opens ? day : null, when: hourMinute(Date.parse(line.at)), about: line.about, refused: false, words: !!line.text, fresh: line.id === arrived, settled: own.current.has(line.id) } };
      }),
      ...written.filter((w) => !ids.has(w.line ?? w.id)).map((line): Entry => ({
        line, quote: quote(line), beside: { day: null, when: t(line.refused ? "talk.refused" : waits ? "talk.waiting" : "talk.sending"), about: line.about, refused: !!line.refused },
      })),
    ];
  }, [recorded, written, waits, arrived]);

  // Counted as Nora counts them: by character, without the space around them.
  const over = [...unsent.use().draft.trim()].length - LONGEST;
  const runtime = useExternalStoreRuntime<Entry>({
    isSendDisabled: over > 0,
    messages: entries,
    convertMessage: asMessage,
    onNew: (message) => take(message, recorded),
    hasEarlier: room.hasNextPage,
    onLoadEarlier: readOn,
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

  return { runtime, over, unavailable: room.isError };
}

/** Sends what waits, one at a time and oldest first, whichever page it was written in. Sent again after no answer or a closed page, it is still one message. */
function useSending(waits: boolean) {
  const client = useQueryClient();
  const { who, waiting } = unsent.use();
  const next = waiting.find((w) => !w.sent && !w.refused)?.id;
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (waits || !next || who === null) return;
    let again: ReturnType<typeof setTimeout>;
    const left = new AbortController();
    const goOn = () => setAttempt((n) => n + 1);
    // Only one open page of this browser is at it at a time.
    void navigator.locks.request(`nora/${who}/sending`, { signal: left.signal }, async () => {
      const first = oldest(who);
      if (left.signal.aborted || !first) return;
      const atHand = client.getQueryData(q.portalLines.queryKey)?.pages.flatMap((page) => page.payload?.lines ?? []) ?? [];
      const { outcome, line }: Act & { line?: string } = await (async (): Promise<Act & { line?: string }> => {
        const answers = first.answers && (await pickedAgain(first.answers, atHand));
        return left.signal.aborted ? { outcome: "unavailable" } : send(who, { ...first, answers });
      })().catch((e): Act => {
        // Somebody else is signed in by now, or nobody: it stays with its writer.
        if (e instanceof SignedOut) { left.abort(); askAgain(); }
        return { outcome: "unavailable" };
      });
      // Its writer may have left meanwhile. Then nothing here bears its id, and the answer changes nothing.
      if (outcome === "unavailable") { if (!left.signal.aborted) again = setTimeout(goOn, 5000); return; }
      if (outcome === "complete") { took(first.id, line); void client.invalidateQueries({ queryKey: q.portalLines.queryKey }); }
      else refuse(first.id, outcome);
      goOn();
    }).catch(() => {});
    return () => { left.abort(); clearTimeout(again); };
  }, [waits, who, next, attempt]); // eslint-disable-line react-hooks/exhaustive-deps
}
