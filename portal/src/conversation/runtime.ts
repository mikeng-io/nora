// The conversation's lines, given to assistant-ui: what is recorded, then what still waits on this
// device. It draws, scrolls, points and quotes; what is said and kept stays with ./unsent.
import { useExternalStoreRuntime, type AppendMessage, type ThreadMessageLike } from "@assistant-ui/react";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { live } from "../api/changes";
import { SignedOut } from "../api/client";
import { sampled } from "../api/demo";
import { LONGEST, pickedAgain, send, type Answering, type PortalLine, type Sent } from "../api/messages";
import { readNewest } from "../api/newest";
import type { AskedAbout } from "../api/proposed";
import { q } from "../api/queries";
import { t, type MessageKey } from "../i18n";
import { askAgain } from "../shell/session";
import { dayHeading, hourMinute } from "../time";
import { stir } from "../thread/mood";
import { sentAlong, useAllHeld, withWords } from "./files";
import { answered, answering, shown } from "./lines";
import { talk } from "./state";
import { drop, mark, oldest, refuse, say, took, type, unsent, type Waiting } from "./unsent";
import { voice } from "./voice";

/** What a line carries beside its words: its day when it is the first of one, when it was said or how its sending goes, whether she refused it, whether it came while the page was open, and whether it stood here already as something sent. */
export type Beside = { day: string | null; when: string; about: AskedAbout | null; refused: boolean; /** Not on its way yet, so it can still be taken back. */ held?: boolean; fresh?: boolean; settled?: boolean; /** Whether she said something in it: only words can be answered. */ words?: boolean; spoken?: PortalLine["spoken"]; /** No answer to it will come. */ ended?: boolean; /** Says it to her again, where it is the last thing said. */ again?: () => void };
type Entry = { line: PortalLine | Waiting; beside: Beside; quote: { text: string; messageId: string } | null };

const asMessage = ({ line, beside, quote }: Entry): ThreadMessageLike => {
  // What the portal says of files is no word of whoever sent them, so it is neither copied nor quoted with theirs.
  const files = line.files?.length ? [{ type: "data" as const, name: "from" in line ? "files" : "going", data: line.files }] : [];
  const card = "card" in line && line.card ? [{ type: "data" as const, name: "card", data: line.card }] : [];
  return {
    id: line.id,
    role: "from" in line && line.from === "nora" ? "assistant" : "user",
    content: [...(line.text || !files.length ? [{ type: "text" as const, text: line.text }] : []), ...files, ...card],
    metadata: { custom: { ...beside, ...(quote && { quote }) } },
  };
};

/** What the box shows of the words of hers that are answered. `part` is where they stand, once that is known: brought back, they may be on no line that is read yet. */
type Quote = { text: string; messageId: string; part?: Answering["part"] };
const answersOf = (quote: Quote | undefined, lines: PortalLine[]): Answering | null =>
  quote ? (quote.part !== undefined ? { line: quote.messageId, part: quote.part } : answering({ line: quote.messageId, part: quote.text }, lines)) : null;

const take = async (message: AppendMessage, lines: PortalLine[]) => {
  const text = message.content.map((part) => (part.type === "text" ? part.text : "")).join("").trim();
  if (!text) return;
  say(text, talk.about.get(), answersOf(message.metadata.custom.quote as Quote | undefined, lines), withWords());
  sentAlong();
  talk.about.set(null);
};

/** How it goes with a message that no read has shown yet. */
function going({ refused, sent, tried, unanswered, files }: Waiting, waits: boolean, stuck: boolean): MessageKey {
  if (refused) return refused === "denied" ? "talk.denied" : files ? "talk.refusedFiles" : "talk.refused";
  if (sent) return "talk.sending";
  if (waits) return tried ? "talk.waitingTried" : "talk.waiting";
  if (unanswered) return tried ? "talk.unanswered" : "talk.trying";
  return stuck && !tried ? "talk.waiting" : "talk.sending";
}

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

  // Her rosette answers with her: a line that arrives while the page is open, not those it opened with nor what was heard in a call.
  const newest = recorded.findLast((l) => l.from === "nora" && !l.spoken), hers = newest?.id;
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
    // While one gets no answer, those after it have not been tried.
    const stuck = written.some((w) => w.unanswered && !w.sent && !w.refused);
    return [
      ...recorded.map((line): Entry => {
        const day = dayHeading(Date.parse(line.at));
        const opens = day !== last;
        last = day;
        const ended = line.answer === "ended";
        // Asked again it must be the same. Its files went once and for all, and picked words of hers can only be found where her line was read.
        const same = !line.answers?.part || ids.has(line.answers.line);
        const again = ended && line.text && !line.files.length && same && line === recorded.at(-1) && !written.length ? () => say(line.text, line.about, line.answers && answering(line.answers, recorded)) : undefined;
        return { line, quote: quote(line), beside: { ended, again, day: opens ? day : null, when: hourMinute(Date.parse(line.at)), about: line.about, refused: false, words: !!line.text, spoken: line.spoken, fresh: line.id === arrived, settled: own.current.has(line.id) } };
      }),
      ...written.filter((w) => !ids.has(w.line ?? w.id)).map((line): Entry => ({
        line, quote: quote(line), beside: { day: null, when: t(going(line, waits, stuck)), about: line.about, refused: !!line.refused, held: !line.sent && !line.refused && !line.tried && (waits || !!line.unanswered || stuck) },
      })),
    ];
  }, [recorded, written, waits, arrived]);

  // Counted as Nora counts them: by character, without the space around them.
  const over = [...unsent.use().draft.trim()].length - LONGEST, speaking = voice.use().on, ready = useAllHeld() && !speaking;
  const runtime = useExternalStoreRuntime<Entry>({
    isSendDisabled: over > 0 || !ready,
    messages: entries,
    convertMessage: asMessage,
    onNew: (message) => take(message, recorded),
    hasEarlier: room.hasNextPage,
    onLoadEarlier: readOn,
  });

  // What is typed is kept on the device as it is typed, and comes back when its writer does.
  const read = useRef(recorded);
  read.current = recorded;
  useEffect(() => {
    const box = runtime.thread.composer;
    let showing = false;
    const show = () => {
      const { draft, answers } = unsent.get(), { text, quote } = box.getState() as { text: string; quote: Quote | undefined };
      const words = answers && (answered(answers, read.current) || t("talk.quoteKept"));
      // Her words are put in again once her line is read, but never in place of those that were picked here.
      const other = answers ? quote?.messageId !== answers.line || (quote.part !== undefined && quote.text !== words) : !!quote;
      showing = true;
      if (text !== draft) box.setText(draft);
      if (other) box.setQuote(answers ? { text: words!, messageId: answers.line, part: answers.part } as Quote : undefined);
      showing = false;
    };
    const keep = () => {
      const { text, quote } = box.getState(), { draft } = unsent.get(), answers = answersOf(quote, read.current);
      if (showing || (text === draft && JSON.stringify(answers) === JSON.stringify(unsent.get().answers))) return;
      type(text, answers);
      if (text !== draft) stir("typed");
    };
    show();
    const off = [unsent.subscribe(show), box.subscribe(keep)];
    return () => off.forEach((stop) => stop());
  }, [runtime, recorded]);

  return { runtime, over, room, /** Undefined until they are read. */ lines: room.data && recorded, arrived: arrived === hers ? newest : undefined };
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
      const { outcome, line } = await (async (): Promise<Sent> => {
        const answers = first.answers && (await pickedAgain(first.answers, atHand));
        if (left.signal.aborted) return { outcome: "unavailable" };
        mark(first.id, { tried: true });
        return send(who, { ...first, answers });
      })().catch((e): Sent => {
        // Somebody else is signed in by now, or nobody: it stays with its writer.
        if (e instanceof SignedOut) { left.abort(); askAgain(); }
        return { outcome: "unavailable" };
      });
      // Its writer may have left meanwhile. Then nothing here bears its id, and the answer changes nothing.
      if (outcome === "unavailable") { if (!left.signal.aborted) { mark(first.id, { unanswered: true }); again = setTimeout(goOn, 5000); } return; }
      if (outcome === "complete") { took(first.id, line); void readNewest(client); }
      else refuse(first.id, outcome);
      goOn();
    }).catch(() => {});
    return () => { left.abort(); clearTimeout(again); };
  }, [waits, who, next, attempt]); // eslint-disable-line react-hooks/exhaustive-deps
}
