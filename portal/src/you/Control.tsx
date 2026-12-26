import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, MonitorSmartphone, ScanFace, SquareTerminal } from "lucide-react";
import { useEffect, useRef, useState, type ComponentProps } from "react";
import { Unavailable, Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { holdsText, unsent } from "../conversation/unsent";
import { listed, t } from "../i18n";
import { Pane, Row } from "../shell/panes";
import { withProof } from "../shell/proof";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { Accounts } from "./Accounts";
import { FaceAnswers, useRecognition } from "./Faces";
import { settle, useActHere } from "./keyboard";
import { Ask, leave, Part, Rows, useEachHere } from "./parts";
import { Proofs } from "./Proofs";
import { References } from "./References";
import { Rings, RingsUnread } from "./Rings";
import { Button } from "@portal/ui/button";
import { Switch } from "@portal/ui/switch";

/** What is yours to control: where Nora knows you, how you get in, and what she may do. What has no route yet is drawn from the sample alone. */
export function Control() {
  return (
    <div className="panes">
      <Accounts />
      <Pane title={t("you.ways")}>
        <Devices />
        <Proofs />
        <Clients />
      </Pane>
      <Pane title={t("you.choices")}>
        <SocialReading />
        <Recognition />
      </Pane>
    </div>
  );
}

function Devices() {
  const sessions = useQuery(q.sessions), client = useQueryClient();
  const [ending, setEnding] = useState<string | null>(null);
  /** Whether signing out waits for a word about what was not sent; false once they stayed. */
  const [warned, setWarned] = useState<boolean | null>(null);
  const { act, busy, failure } = useActHere();
  const own = unsent.use();
  const written = holdsText(own);
  const end = async (id: string, here: boolean, leaving: () => () => void) => {
    if (here && written && !warned) return setWarned(true);
    const away = leaving();
    setEnding(id);
    const done = await act(async (person) => {
      const said = await submit("/v1/management/operations", person, { kind: "end_session", subject: id });
      // It has ended already, which is what was asked for.
      return said.reason === "no_such_session" ? { outcome: "complete" } : said;
    });
    if (done && here) {
      return leave();
    }
    if (done) {
      // Nora said it is over, so it goes even when the list cannot be read right after.
      client.setQueryData(q.sessions.queryKey, (said) => said?.payload ? { ...said, payload: { ...said.payload, items: said.payload.items.filter((s) => s.id !== id) } } : said);
      away();
    }
    await client.invalidateQueries({ queryKey: q.sessions.queryKey });
  };
  return (
    <Part title={t("you.devices")}>
      {failure}
      <Held read={sessions} what={t("read.devices")}>{({ items }) => (
        <Rows of={[...items].sort((a, b) => Number(b.current) - Number(a.current))}>{(s, leaving) => (
          <>
            {/* Nora does not say what kind of device it is, so one mark stands for all. */}
            <Row
              mark={<MonitorSmartphone className="i" aria-hidden="true" />} here={s.current} id={`d-${s.id}`}
              name={s.current ? t("you.thisDevice") : t("you.otherDevice")} line={t(s.method === "code" ? "you.signedInCode" : "you.signedIn", { time: clock(s.opened_at) })}
            >
              {!(s.current && warned) && (
                <Button variant="outline" size="sm" aria-describedby={`d-${s.id} d-${s.id}-line`} autoFocus={s.current && warned === false} disabled={busy && ending === s.id} onClick={() => void end(s.id, s.current, leaving)}>
                  {s.current ? t("you.signOut") : t("you.endSession")}
                </Button>
              )}
            </Row>
            <Rings session={s.id} />
            {s.current && warned && <Ask note={t("you.unsent")} yes={t("you.signOutDiscard")} no={t("you.stay")} busy={busy && ending === s.id} onYes={() => void end(s.id, true, leaving)} onNo={() => setWarned(false)} />}
          </>
        )}</Rows>
      )}</Held>
      <RingsUnread />
    </Part>
  );
}

type App = Schemas["ClientSignInItem"];
/** One that this page has no words for yet is said to be there, and never by Nora's own name for it. */
const inWords = (kind: NonNullable<App["kinds"]>[number]) => t(`you.may.${kind}`) ?? t("you.mayOther");
const mayDo = (kinds: NonNullable<App["kinds"]>) => kinds.length ? t("you.mayDo", { what: listed([...new Set(kinds.map(inWords))]) }) : t("you.mayLook");

/** The apps that act for you. Until one was ever read, Nora does not say whether apps are off here or cannot be read just now, so the page says both. */
function Clients() {
  const clients = useQuery(q.clients), client = useQueryClient();
  const { each, under, failure } = useEachHere();
  const end = async (id: string, leaving: () => () => void) => {
    const away = leaving();
    const done = await each(id, async (person) => {
      const said = await submit("/v1/management/operations", person, { kind: "end_session", subject: id });
      // It has ended already, which is what was asked for.
      return said.reason === "no_such_session" ? { outcome: "complete" } : said;
    });
    if (done) {
      client.setQueryData(q.clients.queryKey, (said) => said?.payload ? { ...said, payload: { ...said.payload, items: said.payload.items.filter((c) => c.id !== id) } } : said);
      away();
    }
    await client.invalidateQueries({ queryKey: q.clients.queryKey });
  };
  const maybeOff = !clients.data && clients.error instanceof Unavailable && !(clients.error instanceof Unserved);
  return (
    <Part title={t("you.clients")} {...(!maybeOff && { note: t("you.clientsNote") })}>
      {failure}
      {maybeOff ? (
        <div className="maybe-off">
          <p className="small soft" role="status">{t("you.clientsMaybeOff")}</p>
          <Button variant="ghost" size="sm" disabled={clients.isFetching} onClick={() => void clients.refetch()}>{t("lost.again")}</Button>
        </div>
      ) : <Held read={clients} what={t("read.clients")} none={t("you.noClients")}>{({ items }) => (
        <Rows of={items}>{(c, leaving) => (
          <Row mark={<SquareTerminal className="i" aria-hidden="true" />} id={`a-${c.id}`} name={t("you.clientNamed", { name: c.claimed_name })}
            line={<>{c.kinds === null ? <strong>{t("you.mayAll")}</strong> : mayDo(c.kinds)}<br />{t("you.clientSince", { time: clock(c.approved_at) })}</>}
          >
            <Button variant="outline" size="sm" aria-describedby={`a-${c.id} a-${c.id}-line`} disabled={under.has(c.id)} onClick={() => void end(c.id, leaving)}>{t("you.endClient")}</Button>
          </Row>
        )}</Rows>
      )}</Held>}
    </Part>
  );
}

/** Whether Nora reads what they post in public. Turning it off only takes something from her, so it can be done also while she cannot say how it stands. */
function SocialReading() {
  const choices = useQuery(q.choices), client = useQueryClient();
  const { act, busy, failure } = useActHere();
  const turn = async (to: "on" | "off") => {
    const done = await act((person) => withProof(() => submit("/v1/management/operations", person, { kind: to === "on" ? "turn_on_social_reading" : "turn_off_social_reading" })));
    // Nora said it is done, so that stands even when she cannot be read right after.
    if (done) client.setQueryData(q.choices.queryKey, { outcome: "ok", when: new Date().toISOString(), payload: { state: to } });
    await client.invalidateQueries({ queryKey: q.choices.queryKey });
  };
  return (
    <Held read={choices} what={t("read.choices")}>
      {({ state }) => (
        <>
          <Row mark={<Globe className="i" aria-hidden="true" />} id="c-social" name={t("you.social")} line={t(state ? "you.socialNote" : "you.socialUnknown")}>
            {state ? <Switch nativeButton render={<button type="button" />} aria-labelledby="c-social" checked={state === "on"} disabled={busy} onCheckedChange={(to) => void turn(to ? "on" : "off")} />
              : <Button variant="outline" size="sm" aria-describedby="c-social" disabled={busy} onClick={() => void turn("off")}>{t("you.recognition.offConfirm")}</Button>}
          </Row>
          {failure}
        </>
      )}
    </Held>
  );
}

/** A yes shows its first names only after Nora's next look, which may be a day away. */
const DAY = 24 * 60 * 60_000;

/** Whether Nora may name them, by their yes or because members are included here. */
const named = (state: Schemas["RecognitionItem"]["state"]) => state === "on" || state === "included";

/** The answers to the question, drawn as this page draws what is pressed; the card over other pages has its own. */
const Choice = (props: ComponentProps<"button">) => <Button variant="outline" {...props} />;

/** Whether Nora names you in pictures: not on here, not answered, included without having been asked, yes or no. Turning it off deletes the face she keeps under your name, so it is asked once more. */
function Recognition() {
  const recognition = useQuery(q.recognition);
  const [asked, setAsked] = useState(false);
  /** Whether taking the last picture away has turned it off just now. */
  const [last, setLast] = useState(false);
  const { turn: say, busy, failure } = useRecognition();
  // The switch cannot hold the focus while the question stands, so it gets it back after.
  const lever = useRef<HTMLButtonElement>(null), owed = useRef(false);
  useEffect(() => {
    if (asked) owed.current = true;
    else if (owed.current && !busy) { owed.current = false; lever.current?.focus(); }
  }, [asked, busy]);
  const turn = async (to: "on" | "off") => { setLast(false); await say(to); setAsked(false); };
  return (
    <Held read={recognition} what={t("read.recognition")}>
      {({ state, since, everywhere, group_pictures: chats }) => (
        <>
          <Row mark={<ScanFace className="i" aria-hidden="true" />} id="c-recognition" name={t("you.recognition")}
            line={<>{t(`you.recognition.${state}`)}{named(state) && chats && <> {t("faces.chats")}</>}{everywhere === false && <> {t("faces.partly")}</>}{state === "on" && since && Date.now() - Date.parse(since) < DAY && <> {t("faces.afterYes")}</>}</>}
          >
            {(named(state) || state === "off") && <Switch nativeButton render={<button type="button" />} ref={lever} aria-labelledby="c-recognition" checked={named(state)} disabled={busy || asked} onCheckedChange={(to) => (to ? void turn("on") : setAsked(true))} />}
          </Row>
          {state === "unanswered" && <div className="faceq"><h3 id="faces-q">{t("faces.title")}</h3><FaceAnswers by="faces-q" busy={busy} chats={chats} Answer={Choice} onAnswer={(to) => void turn(to).then(() => requestAnimationFrame(() => settle(lever.current)))} /></div>}
          {everywhere === false && <Button variant="outline" size="sm" aria-describedby="c-recognition" disabled={busy} onClick={() => void turn("on")}>{t("faces.yesThere")}</Button>}
          {last && state === "off" && <p className="small" role="status">{t("faces.wasLast")}</p>}
          {asked && <Ask note={t("you.recognition.offNote")} yes={t("you.recognition.offConfirm")} no={t("you.recognition.leave")} busy={busy} onYes={() => void turn("off")} onNo={() => setAsked(false)} />}
          {failure}
          {named(state) && <References off={() => setLast(true)} />}
        </>
      )}
    </Held>
  );
}
