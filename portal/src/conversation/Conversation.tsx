import { useQuery } from "@tanstack/react-query";
import { Link, useRouterState } from "@tanstack/react-router";
import { ArrowUp, Check, CornerDownRight, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { proposed, type AskedAbout, type Card, type PortalLine } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { t, type MessageKey } from "../i18n";
import { useOffline } from "../shell/online";
import { clock } from "../time";
import { talk } from "./state";
import { say, unsent } from "./unsent";

/** Suggestions follow the place the conversation was opened over. */
function suggestions(path: string): MessageKey[] {
  if (path.startsWith("/circle") || path.startsWith("/people")) return ["talk.suggest.nearest", "talk.suggest.leftHill"];
  if (path.startsWith("/you")) return ["talk.suggest.mornings"];
  return ["talk.suggest.whyHarbour", "talk.suggest.late"];
}

export function Conversation({ onClose }: { onClose: () => void }) {
  const lines = useQuery(q.portalLines);
  const progress = useQuery(q.progress);
  const about = talk.about.use();
  const offline = useOffline();
  const path = useRouterState({ select: (s) => s.location.pathname });
  const written = unsent.use();
  const refused = useSending(offline);
  const recorded = new Set(lines.data?.payload?.map((l) => l.id));
  const waiting = written.waiting.filter((w) => !recorded.has(w.id));
  const log = useRef<HTMLDivElement>(null);

  const count = (lines.data?.payload?.length ?? 0) + waiting.length + (progress.data?.payload ? 1 : 0);
  useLayoutEffect(() => {
    const el = log.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }, [count]);

  const type = (draft: string) => unsent.set({ ...unsent.get(), draft });
  const send = (said: string, typed = true) => {
    const body = said.trim();
    if (!body) return;
    say(body, talk.about.get());
    talk.about.set(null);
    if (typed) type("");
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
          <div key={w.id} className="m me swap">
            {w.about && <About about={w.about} />}
            <div className="bub">{w.text}</div>
            <span className="from">{t(offline ? "talk.waiting" : "talk.sending")}</span>
          </div>
        ))}
        {refused && <p className="note bad">{t("talk.refused")}</p>}
        {progress.data?.payload && (
          <div className="prog" role="status">
            <i />
            <span className="swap" key={progress.data.payload.step}>{t(`talk.step.${progress.data.payload.step}`)}</span>
          </div>
        )}
      </div>
      <form className="comp" onSubmit={(e) => (e.preventDefault(), send(written.draft))}>
        <div className="sug">
          {suggestions(path).map((k) => (
            <button type="button" key={k} onClick={() => send(t(k), false)}>{t(k)}</button>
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
            value={written.draft}
            onChange={(e) => type(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                send(written.draft);
              }
            }}
          />
          <button className="b pri" disabled={!written.draft.trim()} aria-label={t("talk.send")}>
            <ArrowUp className="i" aria-hidden="true" />
          </button>
        </div>
      </form>
    </>
  );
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

function About({ about }: { about: AskedAbout }) {
  return (
    <span className="about">
      <CornerDownRight className="i" aria-hidden="true" />
      <span>{about.label || t("talk.aboutKept")}</span>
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
