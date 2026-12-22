import { ActionBarPrimitive, AssistantRuntimeProvider, AuiIf, MessagePrimitive, SelectionToolbarPrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { useQuery } from "@tanstack/react-query";
import { Check, Copy, Reply, X } from "lucide-react";
import { q } from "../api/queries";
import { CardView } from "../cards/CardView";
import { t } from "../i18n";
import { useOffline } from "../shell/online";
import { session } from "../shell/session";
import { About, Composer } from "./Composer";
import { Rosette } from "../thread/Rosette";
import { Strand } from "../thread/Strand";
import { useConversation, type Beside } from "./runtime";
import { drop, say, unsent } from "./unsent";

export default function Conversation({ onClose }: { onClose: () => void }) {
  const { sure } = session.use();
  const progress = useQuery(q.progress).data?.payload;
  const { runtime, unavailable } = useConversation(useOffline() || !sure);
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
          {unavailable && <p className="note bad">{t("talk.unavailable")}</p>}
          <AuiIf condition={(s) => s.thread.hasEarlier}>
            <ThreadPrimitive.LoadEarlier className="b q sm earlier">{t("talk.earlier")}</ThreadPrimitive.LoadEarlier>
          </AuiIf>
          <ThreadPrimitive.Messages>{() => <Line />}</ThreadPrimitive.Messages>
          {progress && (
            <div className="prog" role="status">
              <Strand />
              <span className="swap" key={progress.step}>{t(`talk.step.${progress.step}`)}</span>
            </div>
          )}
        </ThreadPrimitive.Viewport>
        <SelectionToolbarPrimitive.Root className="onsel">
          <SelectionToolbarPrimitive.Quote className="b sm">
            <Reply className="i" aria-hidden="true" />
            {t("talk.quote")}
          </SelectionToolbarPrimitive.Quote>
        </SelectionToolbarPrimitive.Root>
        <Composer />
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}

function Line() {
  const hers = useAuiState((s) => s.message.role === "assistant");
  const { day, when, about, refused } = useAuiState((s) => s.message.metadata.custom) as Beside;
  return (
    <>
      {day && <h3 className="dayline">{day}</h3>}
      <MessagePrimitive.Root className={`m ${hers ? "hers" : "mine"} swap`}>
        {about && <About about={about} />}
        <MessagePrimitive.Quote>{({ text }) => <span className="about"><Reply className="i" aria-hidden="true" /><q>{text}</q></span>}</MessagePrimitive.Quote>
        <MessagePrimitive.Parts components={{ Text: hers ? Hers : Mine, data: { by_name: { card: Attached } } }} />
        <span className={refused ? "from bad" : "from"} role={refused ? "alert" : undefined}>{when}{hers && <Doing />}</span>
        {refused && <Refused />}
      </MessagePrimitive.Root>
    </>
  );
}

const Mine = ({ text }: { text: string }) => <div className="bub" data-aui-quote-selectable="false">{text}</div>;
/** Only her words are answered by quoting them: a card's records may read differently later. */
const Hers = ({ text }: { text: string }) => <div className="bub" data-aui-quote-selectable="">{text}</div>;
const Attached = ({ data }: { data: unknown }) => <CardView card={data} />;

/** She would not take a line: its writer says it again, or lets it go. */
function Refused() {
  const id = useAuiState((s) => s.message.id);
  const again = () => {
    const said = unsent.get().waiting.find((w) => w.id === id);
    drop(id);
    if (said) say(said.text, said.about, said.quote);
  };
  return (
    <div className="quickopts">
      <button type="button" className="b sm" onClick={again}>{t("talk.again")}</button>
      <button type="button" className="b q sm" onClick={() => drop(id)}>{t("talk.drop")}</button>
    </div>
  );
}

/** What can be done with a line of hers. */
function Doing() {
  const aui = useAui();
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
