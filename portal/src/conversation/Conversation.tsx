import { useQuery } from "@tanstack/react-query";
import { Link, useRouterState } from "@tanstack/react-router";
import { ArrowUp, Check, CornerDownRight, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { demo } from "../api/demo";
import { proposed, type AskedAbout, type Card, type PortalLine } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { t, type MessageKey } from "../i18n";
import { clock } from "../time";
import { talk } from "./state";

/** Suggestions follow the place the conversation was opened over. */
function suggestions(path: string): MessageKey[] {
  if (path.startsWith("/circle") || path.startsWith("/people")) return ["talk.suggest.nearest", "talk.suggest.leftHill"];
  if (path.startsWith("/you")) return ["talk.suggest.mornings"];
  return ["talk.suggest.whyHarbour", "talk.suggest.late"];
}

type Waiting = { key: number; text: string; about: AskedAbout | null };

export function Conversation({ onClose }: { onClose: () => void }) {
  const lines = useQuery(q.portalLines);
  const progress = useQuery(q.progress);
  const about = talk.about.use();
  const offline = demo.offline.use();
  const path = useRouterState({ select: (s) => s.location.pathname });
  const [text, setText] = useState("");
  const [waiting, setWaiting] = useState<Waiting[]>([]);
  const log = useRef<HTMLDivElement>(null);

  const count = (lines.data?.payload?.length ?? 0) + waiting.length + (progress.data?.payload ? 1 : 0);
  useLayoutEffect(() => {
    const el = log.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }, [count]);

  // What was written offline waits on this device and is sent once, when Nora can be reached.
  useEffect(() => {
    if (offline || waiting.length === 0) return;
    const queue = waiting;
    setWaiting([]);
    for (const w of queue) void proposed.sendMessage(w.text, w.about);
  }, [offline, waiting]);

  const send = (said: string) => {
    const body = said.trim();
    if (!body) return;
    const asked = talk.about.get();
    talk.about.set(null);
    setText("");
    if (demo.offline.get()) setWaiting((w) => [...w, { key: Date.now(), text: body, about: asked }]);
    else void proposed.sendMessage(body, asked);
  };

  return (
    <>
      <div className="chead">
        <img className="nv on" src={emblem} alt="" />
        <div>
          <b>Nora</b>
          <div className="small soft">{t("talk.where")}</div>
        </div>
        <button className="ib" onClick={onClose} aria-label={t("talk.close")}>
          <X className="i" aria-hidden="true" />
        </button>
      </div>
      <div className="log" ref={log} role="log" aria-live="polite">
        {lines.isError && <p className="note bad">{t("talk.unavailable")}</p>}
        {lines.data?.payload?.map((line) => <Line key={line.id} line={line} />)}
        {waiting.map((w) => (
          <div key={w.key} className="m me swap">
            {w.about && <About about={w.about} />}
            <div className="bub">{w.text}</div>
            <span className="from">{t("talk.waiting")}</span>
          </div>
        ))}
        {progress.data?.payload && (
          <div className="prog" role="status">
            <i />
            <span className="swap" key={progress.data.payload.step}>{t(`talk.step.${progress.data.payload.step}`)}</span>
          </div>
        )}
      </div>
      <form className="comp" onSubmit={(e) => (e.preventDefault(), send(text))}>
        <div className="sug">
          {suggestions(path).map((k) => (
            <button type="button" key={k} onClick={() => send(t(k))}>{t(k)}</button>
          ))}
        </div>
        {about && (
          <div className="ctx">
            <About about={about} />
            <button type="button" className="ib" onClick={() => talk.about.set(null)} aria-label={t("talk.aboutClear")}>
              <X className="i" aria-hidden="true" />
            </button>
          </div>
        )}
        <div className="say">
          <label className="sr" htmlFor="say">{t("talk.placeholder")}</label>
          <textarea
            id="say"
            rows={1}
            placeholder={t("talk.placeholder")}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                send(text);
              }
            }}
          />
          <button className="b pri" aria-label={t("talk.send")}>
            <ArrowUp className="i" aria-hidden="true" />
          </button>
        </div>
      </form>
    </>
  );
}

function About({ about }: { about: AskedAbout }) {
  return (
    <span className="about">
      <CornerDownRight className="i" aria-hidden="true" />
      <span>{about.label}</span>
    </span>
  );
}

function Line({ line }: { line: PortalLine }) {
  return (
    <div className={`m ${line.from === "person" ? "me" : "her"} swap`}>
      {line.about && <About about={line.about} />}
      <div className="bub">{line.text}</div>
      {line.card && <CardView card={line.card} />}
      <span className="from">{clock(line.at)}</span>
    </div>
  );
}

function CardView({ card }: { card: Card }) {
  if (card.kind === "draft") return <DraftCard card={card} />;
  if (card.kind === "moment") return <MomentCard card={card} />;
  return (
    <div className="card">
      {card.places.length > 0 && (
        <CityPicture points={card.places.map((p) => p.at)} marks={card.places.map((p) => ({ key: p.id, at: p.at }))} margin={36} />
      )}
      <div className="pad">
        <dl>
          <dt />
          {card.columns.map((c) => <dd key={c}><b>{c}</b></dd>)}
          {card.rows.map((r) => [
            <dt key={r.label}>{r.label}</dt>,
            ...r.values.map((v, i) => <dd key={r.label + i}>{v}</dd>),
          ])}
        </dl>
        {card.offer && <OfferChips offerId={card.offer} />}
        {card.thread && (
          <Link className="b q sm" style={{ justifySelf: "start", marginLeft: -12 }} to="/threads/$id" params={{ id: card.thread }} viewTransition>
            {t("talk.openThread")}
          </Link>
        )}
      </div>
    </div>
  );
}

/** A moment on the map, which opens there with everyone where they were. */
function MomentCard({ card }: { card: Extract<Card, { kind: "moment" }> }) {
  return (
    <Link className="card moment" to="/circle" search={{ ...(card.who && { who: card.who }), at: card.at }} viewTransition>
      <CityPicture points={card.marks.map((m) => m.at)} marks={card.marks.map((m, i) => ({ key: String(i), at: m.at, person: m.person }))} closest={14.8} />
      <span className="pad">
        <b>{card.label}</b>
        <span className="small soft">{t("talk.openMap")}</span>
      </span>
    </Link>
  );
}

export function OfferChips({ offerId }: { offerId: string }) {
  const offer = useQuery(q.offer(offerId));
  const o = offer.data?.payload;
  if (!o) return null;
  return (
    <div className="quickopts" role="group" aria-label={o.question}>
      {o.options.map((opt) => (
        <button key={opt.id} type="button" className="chip" aria-pressed={o.mine === opt.id} onClick={() => void proposed.pick(o.id, opt.id)}>
          {opt.label}
        </button>
      ))}
    </div>
  );
}

function DraftCard({ card }: { card: Extract<Card, { kind: "draft" }> }) {
  return (
    <div className="card">
      <div className="pad">
        <div className="small soft">{t("talk.draftTo", { room: card.room })}</div>
        <div>{card.text}</div>
        {card.sent ? (
          <span className="st swap" style={{ color: "var(--ok)" }}>
            <Check className="i" aria-hidden="true" />
            {t("talk.draftSent", { room: card.room })}
          </span>
        ) : (
          <button className="b pri" style={{ justifySelf: "start" }} onClick={() => void proposed.approveDraft(card.id)}>
            {t("talk.draftSend")}
          </button>
        )}
      </div>
    </div>
  );
}
