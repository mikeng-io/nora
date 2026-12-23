import { ActionBarPrimitive, AssistantRuntimeProvider, AuiIf, MessagePrimitive, SelectionToolbarPrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { Check, Copy, Reply, X } from "lucide-react";
import { LONGEST, type PortalLine } from "../api/messages";
import { CardView } from "../cards/CardView";
import { parts, t } from "../i18n";
import { useOffline } from "../shell/online";
import { session } from "../shell/session";
import { Nothing, Waiting } from "../shell/states";
import { About, Composer } from "./Composer";
import { still } from "../thread/pace";
import { ReadNotice } from "../threads/ReadNotice";
import { Rosette } from "../thread/Rosette";
import { useProgress } from "./progress";
import { useConversation, type Beside } from "./runtime";
import { drop, say, unsent } from "./unsent";
import { Working } from "./Working";

export default function Conversation({ onClose }: { onClose: () => void }) {
  const { sure } = session.use();
  const step = useProgress();
  const { runtime, room, over } = useConversation(useOffline() || !sure);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <div className="chead">
        <Rosette size={48} />
        <div>
          <b>Nora</b>
          <div className="small soft">{t("talk.where")}</div>
        </div>
        <button className="ib" onClick={onClose} aria-label={t("talk.close")}>
          <X className="i" aria-hidden="true" />
        </button>
      </div>
      <ThreadPrimitive.Root className="talkin">
        <ThreadPrimitive.Viewport className="log" role="log" aria-live="polite" tabIndex={0} aria-label={t("talk.label")}>
          <ReadNotice error={room.error} what={t("read.talk")} />
          {room.isPending && <Waiting what={t("read.talk")} like="talk" many={5} />}
          {room.isSuccess && <ThreadPrimitive.Empty><Nothing>{t("talk.none")}</Nothing></ThreadPrimitive.Empty>}
          <AuiIf condition={(s) => s.thread.hasEarlier}>
            <ThreadPrimitive.LoadEarlier className="b q sm earlier">{t("talk.earlier")}</ThreadPrimitive.LoadEarlier>
          </AuiIf>
          <ThreadPrimitive.Messages>{() => <Line />}</ThreadPrimitive.Messages>
          {step && <Working step={step} />}
        </ThreadPrimitive.Viewport>
        <SelectionToolbarPrimitive.Root className="onsel">
          <SelectionToolbarPrimitive.Quote className="b sm">
            <Reply className="i" aria-hidden="true" />
            {t("talk.quote")}
          </SelectionToolbarPrimitive.Quote>
        </SelectionToolbarPrimitive.Root>
        {over > 0 && <p className="small danger" role="status">{t("talk.tooLong", { over, most: LONGEST })}</p>}
        <Composer />
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}

function Line() {
  const hers = useAuiState((s) => s.message.role === "assistant");
  const { day, when, about, refused, fresh, settled, ended, again } = useAuiState((s) => s.message.metadata.custom) as Beside;
  return (
    <>
      {day && <h3 className="dayline">{day}</h3>}
      <MessagePrimitive.Root className={`m ${hers ? "hers" : "mine"} ${fresh ? "fresh" : settled ? "" : "swap"}`}>
        {about && <About about={about} />}
        <MessagePrimitive.Quote>{(quote) => <Answered {...quote} />}</MessagePrimitive.Quote>
        <MessagePrimitive.Parts components={{ Text: hers ? Hers : Mine, data: { by_name: { card: Attached } } }} />
        <span className={refused ? "from bad" : "from"} role={refused ? "alert" : undefined} data-aui-quote-selectable="false">{ended ? parts([when, t("talk.ended")]) : when}{hers && <Doing />}</span>
        {refused && <Refused />}
        {again && <div className="quickopts"><button type="button" className="b q sm" onClick={again}>{t("talk.askAgain")}</button></div>}
      </MessagePrimitive.Root>
    </>
  );
}

const Mine = ({ text }: { text: string }) => <div className="bub" data-aui-quote-selectable="false">{text}</div>;
/** Only her words are answered by quoting them: a card's records may read differently later. */
function Hers({ text }: { text: string }) {
  const { words } = useAuiState((s) => s.message.metadata.custom) as Beside;
  return <div className="bub" tabIndex={-1} data-aui-quote-selectable={words ? "" : "false"}>{text}</div>;
}
function Attached({ data }: { data: NonNullable<PortalLine["card"]> }) {
  const message = useAuiState((s) => s.message.id);
  return <CardView {...data} message={message} />;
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

/** She would not take a line: its writer says it again, or lets it go. One that answered hers goes without that, since her line is not there to answer. */
function Refused() {
  const id = useAuiState((s) => s.message.id);
  const said = unsent.use().waiting.find((w) => w.id === id);
  const alone = !!said?.answers && said.refused === "rejected";
  const again = () => {
    drop(id);
    if (said) say(said.text, said.about, alone ? null : said.answers);
  };
  return (
    <div className="quickopts">
      <button type="button" className="b sm" onClick={again}>{t(alone ? "talk.againAlone" : "talk.again")}</button>
      <button type="button" className="b q sm" onClick={() => drop(id)}>{t("talk.drop")}</button>
    </div>
  );
}

/** What can be done with a line of hers. */
function Doing() {
  const aui = useAui();
  const { words } = useAuiState((s) => s.message.metadata.custom) as Beside;
  return (
    <ActionBarPrimitive.Root className="doing">
      <ActionBarPrimitive.Copy className="ib" aria-label={t("talk.copy")}>
        <AuiIf condition={(s) => s.message.isCopied}><Check className="i" role="img" aria-label={t("talk.copied")} /></AuiIf>
        <AuiIf condition={(s) => !s.message.isCopied}><Copy className="i" aria-hidden="true" /></AuiIf>
      </ActionBarPrimitive.Copy>
      {words && <button
        type="button" className="ib" aria-label={t("talk.quote")}
        onClick={() => {
          const { id, content } = aui.message.getState();
          const said = content.find((part) => part.type === "text");
          aui.thread.composer().setQuote({ text: said?.text ?? "", messageId: id });
          document.getElementById("say")?.focus({ preventScroll: true });
        }}
      >
        <Reply className="i" aria-hidden="true" />
      </button>}
    </ActionBarPrimitive.Root>
  );
}
