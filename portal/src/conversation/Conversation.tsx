import { ActionBarPrimitive, AssistantRuntimeProvider, AuiIf, MessagePrimitive, SelectionToolbarPrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Check, ChevronRight, Copy, Paperclip, Reply, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { LONGEST, type Carried, type LineFile, type PortalLine } from "../api/messages";
import { q } from "../api/queries";
import { CardView } from "../cards/CardView";
import { DraftsFor, DraftsUnread } from "../cards/Drafts";
import { parts, t, tn } from "../i18n";
import { useNow } from "../now";
import { useOffline } from "../shell/online";
import { session } from "../shell/session";
import { Talked } from "../shell/drawings";
import { Nothing, Waiting } from "../shell/states";
import { atPresent, faults } from "../status/vitals";
import { About, Composer } from "./Composer";
import { bringFiles, takeBack, useLimits } from "./files";
import { Going, LineFiles } from "./LineFiles";
import { addresses } from "./lines";
import { still } from "../thread/pace";
import { ReadNotice } from "../threads/ReadNotice";
import { Rosette } from "../thread/Rosette";
import { useProgress } from "./progress";
import { useConversation, type Beside } from "./runtime";
import { Seen } from "./seen";
import { add, drop, point, say, unsent } from "./unsent";
import { Working } from "./Working";

/** Where one is, or why an answer may take its time, as far as that is known. `away`: there is no way to her. */
function Whether({ away }: { away: boolean }) {
  const offline = useOffline(), read = useQuery(q.health).data, now = useNow();
  const worst = read && faults(atPresent(read, now).filter((p) => p.id === "messages" || p.id === "model"))[0]?.parts[0]?.state;
  const trouble = away ? (offline ? "talk.offline" : "talk.away") : worst === "unavailable" ? "talk.cannot" : worst === "degraded" ? "talk.slow" : null;
  return <div className={trouble ? "small" : "small soft usual"} role="status">{t(trouble ?? "talk.where")}</div>;
}

/** `away` where the conversation covers what the page says of it. */
export default function Conversation({ onClose, away = false }: { onClose: () => void; away?: boolean }) {
  const { sure } = session.use();
  const doing = useProgress();
  const limits = useLimits();
  const { runtime, room, over, lines, arrived } = useConversation(useOffline() || !sure);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <div className="chead">
        <Rosette size={48} />
        <div>
          <Link to="/nora" className="hername">Nora<ChevronRight className="i" aria-hidden="true" /></Link>
          <Whether away={away} />
        </div>
        <button className="ib" onClick={onClose} aria-label={t("talk.close")}>
          <X className="i" aria-hidden="true" />
        </button>
      </div>
      <ThreadPrimitive.Root className="talkin">
        <ThreadPrimitive.Viewport className="log" role="log" aria-live="off" tabIndex={0} aria-label={t("talk.label")}>
          {room.isPending && <Waiting what={t("read.talk")} like="talk" many={5} />}
          {room.isSuccess && <ThreadPrimitive.Empty><Begin /></ThreadPrimitive.Empty>}
          <AuiIf condition={(s) => s.thread.hasEarlier}>
            <ThreadPrimitive.LoadEarlier className="b q sm earlier">{t("talk.earlier")}</ThreadPrimitive.LoadEarlier>
          </AuiIf>
          <ThreadPrimitive.Messages>{() => <Line />}</ThreadPrimitive.Messages>
          {!room.error && <DraftsUnread lines={lines} />}
          {doing && <Working {...doing} />}
        </ThreadPrimitive.Viewport>
        <SelectionToolbarPrimitive.Root className="onsel">
          <SelectionToolbarPrimitive.Quote className="b sm">
            <Reply className="i" aria-hidden="true" />
            {t("talk.quote")}
          </SelectionToolbarPrimitive.Quote>
        </SelectionToolbarPrimitive.Root>
        <Seen lines={lines} />
        {/* Read out as it comes, and nothing else is: neither what was read before nor what the person said. */}
        <p className="sr" role="status">{arrived && <span key={arrived.id}>{t("talk.byHer")} {arrived.text || (arrived.files.length > 0 && tn("talk.sentFiles", arrived.files.length))}</span>}</p>
        <ReadNotice error={room.error} what={t("read.talk")} shownAt={room.data ? room.dataUpdatedAt : undefined} />
        {over > 0 && <p className="small danger" role="status">{t("talk.tooLong", { over, most: LONGEST })}</p>}
        <Composer over={over > 0} />
        {limits && <Drop take={(files) => bringFiles(files, limits)} />}
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}

const EXAMPLES = ["talk.example.remind", "talk.example.find", "talk.example.able"] as const;
/** Before anything was said: a few things to begin with. One that is pressed goes into the box and no further, and never in place of somebody's own words. */
function Begin() {
  const aui = useAui(), draft = unsent.use().draft.trim();
  const own = !!draft && !EXAMPLES.some((key) => t(key) === draft);
  const put = (text: string) => {
    aui.thread.composer().setText(text);
    document.getElementById("say")?.focus({ preventScroll: true });
  };
  return (
    <Nothing drawn={<Talked />}>
      <h3>{t("talk.none")}</h3>
      <p className="small">{t("talk.noneApart")}</p>
      <div className="examples" role="group" aria-label={t("talk.examples")} inert={own}>
        {EXAMPLES.map((key) => <button key={key} type="button" onClick={() => put(t(key))}>{t(key)}</button>)}
      </div>
    </Nothing>
  );
}

function Line() {
  const hers = useAuiState((s) => s.message.role === "assistant");
  const { day, when, about, refused, held, fresh, settled, ended, spoken, camera, again } = useAuiState((s) => s.message.metadata.custom) as Beside;
  return (
    <>
      {day && <h2 className="dayline">{day}</h2>}
      <MessagePrimitive.Root className={`m ${hers ? "hers" : "mine"} ${fresh ? "fresh" : settled ? "" : "swap"}`}>
        <span className="sr" data-aui-quote-selectable="false">{t(hers ? "talk.byHer" : "talk.byYou")}</span>
        {about && <About about={about} />}
        <MessagePrimitive.Quote>{(quote) => <Answered {...quote} />}</MessagePrimitive.Quote>
        <MessagePrimitive.Parts components={{ Text: hers ? Hers : Mine, data: { by_name: { card: Attached, files: Files, going: Carries } } }} />
        <Drafted />
        <span className={refused ? "from bad" : "from"} role={refused ? "alert" : undefined} data-aui-quote-selectable="false">{parts([when, spoken && t(spoken === "cut_off" ? "talk.aloudCut" : "talk.aloud"), spoken && camera && t("talk.camera"), ended && t("talk.ended")])}{hers && <Doing />}</span>
        {refused && <Refused />}
        {held && <Held />}
        {again && <div className="quickopts"><button type="button" className="b q sm" onClick={again}>{t("talk.askAgain")}</button></div>}
      </MessagePrimitive.Root>
    </>
  );
}

/** What was said, with the web addresses in it to be followed. Where one leads is not told where from, and nothing of it is fetched here. */
const Linked = ({ text }: { text: string }) => addresses(text).map((part, i) => (part.address ? <a key={i} href={part.text} target="_blank" rel="noreferrer noopener">{part.text}</a> : part.text));
const Mine = ({ text }: { text: string }) => <div className="bub" data-aui-quote-selectable="false"><Linked text={text} /></div>;
/** Only her words are answered by quoting them: a card's records may read differently later. */
function Hers({ text }: { text: string }) {
  const { words } = useAuiState((s) => s.message.metadata.custom) as Beside;
  // A long answer is a page to read, and stands without a bubble.
  return <div className={text.length > 320 ? "bub reads" : "bub"} tabIndex={-1} data-aui-quote-selectable={words ? "" : "false"}><Linked text={text} /></div>;
}
const Files = ({ data }: { data: LineFile[] }) => <LineFiles of={data} />;
const Carries = ({ data }: { data: Carried[] }) => <Going of={data} />;
function Attached({ data }: { data: NonNullable<PortalLine["card"]> }) {
  const message = useAuiState((s) => s.message.id);
  return <CardView {...data} message={message} />;
}

/** The words that a message asked her to say elsewhere, under the last thing said on it. */
function Drafted() {
  const line = useAuiState(({ message: { id }, thread: { messages } }) => {
    const at = messages.findIndex((m) => m.id === id), last = messages[at + 1]?.role !== "assistant";
    return last ? messages.slice(0, at + 1).findLast((m) => m.role === "user")?.id : undefined;
  });
  return line && <DraftsFor line={line} />;
}

/** What of hers a message answers. It leads back to her line while that is on the page. */
function Answered({ text, messageId }: { text: string; messageId: string }) {
  const here = useAuiState((s) => s.thread.messages.some((m) => m.id === messageId));
  const back = () => {
    const line = document.querySelector(`.log [data-message-id="${CSS.escape(messageId)}"]`);
    line?.scrollIntoView({ block: "center", behavior: still() ? "auto" : "smooth" });
    const words = line?.querySelector<HTMLElement>(".bub");
    words?.focus({ preventScroll: true });
    words?.animate({ outline: ["2px solid var(--copper)", "2px solid transparent"], outlineOffset: ["2px", "2px"] }, { duration: 1_600, easing: "ease-in" });
  };
  const said = <><Reply className="i" aria-hidden="true" /><q>{text}</q></>;
  return here ? <button type="button" className="about back" onClick={back} aria-label={t("talk.toLine", { text })}>{said}</button> : <span className="about"><span className="sr">{t("talk.inReply")}</span>{said}</span>;
}

/** Files that are dragged over the conversation go with the message. */
function Drop({ take }: { take: (files: File[]) => void }) {
  const [over, setOver] = useState(false), mark = useRef<HTMLDivElement>(null), takes = useRef(take);
  takes.current = take;
  useEffect(() => {
    const room = mark.current!.parentElement!, left = new AbortController(), { signal } = left;
    const on = (e: DragEvent) => { if (e.dataTransfer?.types.includes("Files")) { e.preventDefault(); setOver(e.type !== "drop"); if (e.type === "drop") takes.current([...e.dataTransfer.files]); } };
    for (const name of ["dragenter", "dragover", "drop"] as const) room.addEventListener(name, on, { signal });
    room.addEventListener("dragleave", (e) => { if (!room.contains(e.relatedTarget as Node | null)) setOver(false); }, { signal });
    return () => left.abort();
  }, []);
  return <div ref={mark} className="droppable" data-over={over || undefined} aria-hidden="true"><Paperclip className="i" /><span>{t("talk.dropHere")}</span></div>;
}

/** She would not take a line: its writer says it again, or lets it go. One that answered hers goes without that, since her line is not there to answer.
    One with files goes back to where it was written, for she takes no file twice. */
function Refused() {
  const id = useAuiState((s) => s.message.id), limits = useLimits();
  const said = unsent.use().waiting.find((w) => w.id === id);
  const alone = !!said?.answers && said.refused === "rejected";
  const again = () => {
    drop(id);
    if (said) say(said.text, said.about, alone ? null : said.answers, said.files);
  };
  const back = () => {
    if (!said) return;
    takeBack(said.files ?? [], limits);
    const { about, answers } = unsent.get();
    // It is about what it was about, unless other words are being written about something else.
    if (!about && !answers) point({ about: said.about, answers: said.answers });
    if (said.text) add(said.text);
    drop(id);
    document.getElementById("say")?.focus({ preventScroll: true });
  };
  const files = said?.refused === "rejected" && said.files;
  return (
    <div className="quickopts">
      {files ? <button type="button" className="b sm" onClick={back}>{t("talk.backToBox")}</button> : <button type="button" className="b sm" onClick={again}>{t(alone ? "talk.againAlone" : "talk.again")}</button>}
      <button type="button" className="b q sm" onClick={() => drop(id)}>{t("talk.drop")}</button>
    </div>
  );
}

/** It has not gone to her yet, so its writer may think better of it. */
function Held() {
  const id = useAuiState((s) => s.message.id);
  return <div className="quickopts"><button type="button" className="b q sm" onClick={() => drop(id)}>{t("talk.drop")}</button></div>;
}

/** What can be done with a line of hers that says something. */
function Doing() {
  const aui = useAui();
  const { words } = useAuiState((s) => s.message.metadata.custom) as Beside;
  if (!words) return null;
  return (
    <ActionBarPrimitive.Root className="doing">
      <ActionBarPrimitive.Copy className="ib" aria-label={t("talk.copy")}>
        <AuiIf condition={(s) => s.message.isCopied}><Check className="i" role="img" aria-label={t("talk.copied")} /></AuiIf>
        <AuiIf condition={(s) => !s.message.isCopied}><Copy className="i" aria-hidden="true" /></AuiIf>
      </ActionBarPrimitive.Copy>
      <button
        type="button" className="ib" aria-label={t("talk.quote")}
        onClick={() => {
          const { id, content } = aui.message.getState();
          const said = content.find((part) => part.type === "text");
          aui.thread.composer().setQuote({ text: said?.text ?? "", messageId: id });
          document.getElementById("say")?.focus({ preventScroll: true });
        }}
      >
        <Reply className="i" aria-hidden="true" />
      </button>
    </ActionBarPrimitive.Root>
  );
}
