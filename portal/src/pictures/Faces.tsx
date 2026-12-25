import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { facesLed } from "../you/Faces";
import { marksQuery, say, shownMarks, wrote, type Mark } from "./marks";

const WHY = { recognition_off: "face.needsYes", already_named: "face.others", no_such_mark: "face.gone", no_such_medium: "face.gone", taken_back: "face.takenBack" } as const satisfies Record<string, MessageKey>;

/** What is known of the faces in an opened picture. Asked only once Nora has given the picture itself. */
export function useFaces(whole: Schemas["MediaDetail"] | null | undefined) {
  const me = useMe()?.person, { data, error, isPending } = useQuery({ ...marksQuery(whole?.id ?? ""), enabled: !!whole });
  const here = useQuery(q.recognition).data?.payload?.state;
  const marks = whole && me ? shownMarks(data?.payload?.items ?? [], whole.people, me.id) : [];
  // Where nobody is recognised no face is looked for, which is no fault and nothing to wait for. A film is never searched, nor what was sent in a private chat, or in another where she names nobody.
  // A no is told before whether anybody is recognised here at all, so after one only a face that was found shows that she looks.
  const looks = !!whole?.faces_sought && !!here && here !== "not_started" && (here !== "off" || !!error || marks.some((m) => m.box)) && !(error instanceof Unserved);
  return { marks, note: !looks ? null : isPending ? "face.looking" as const : error || data?.payload?.complete === false ? "face.notAll" as const : null };
}

/** A frame around each face that was found, with the name where there is one. */
export function Frames({ marks, picked, pick }: { marks: Mark[]; picked: string | undefined; pick: (id: string) => void }) {
  const names = useNames();
  return marks.map(({ id, box, state, person }) => box && (
    <button
      key={id} type="button" className="face" data-state={state} data-high={box.y + box.height > 0.86 || undefined} aria-pressed={picked === id} onClick={() => pick(id)}
      aria-label={state === "maybe_you" ? t("face.maybe") : person ? names([person]) : t("face.noName")}
      style={{ left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.width * 100}%`, height: `${box.height * 100}%` } as CSSProperties}
    >
      {person && <span aria-hidden="true">{state === "maybe_you" ? t("face.maybe") : names([person])}</span>}
    </button>
  ));
}

/** What is said of the face that was picked, or else of the viewer's own, and what they may say of it. */
export function OfFace({ picture, people, marks, picked, framed }: { picture: string; people: Schemas["PersonRef"][]; marks: Mark[]; picked: string | undefined; /** Whether faces can be picked in it. */ framed: boolean }) {
  const me = useMe()!.person, client = useQueryClient(), names = useNames(), { act, busy, failure } = useAct(WHY);
  const [done, setDone] = useState<MessageKey | null>(null), [unasked, setUnasked] = useState(false), [about, setAbout] = useState<string>(), box = useRef<HTMLElement>(null);
  const mine = marks.find((m) => m.person?.id === me.id && m.state !== "maybe_you") ?? marks.find((m) => m.state === "maybe_you"), mark = picked === undefined ? mine : marks.find((m) => m.id === picked);
  // Nobody may speak of another face than the one they picked, so nothing takes its place.
  const lost = picked !== undefined && !mark;
  const named = people.some((p) => p.id === me.id), own = mark ? mark.person?.id === me.id : named && !lost;
  // An answer belongs to the face it was given for, and stays out of sight beside any other.
  const answered = about === picked, told = answered && done, why = answered && failure;
  const tell = async (which: string | null) => {
    if (busy) return;
    setAbout(picked);
    setDone(null);
    setUnasked(false);
    const ok = await act(async (person) => {
      const said = await say(person, picture, marks, which);
      setUnasked(said.reason === "recognition_off");
      return said;
    });
    if (ok) {
      wrote(client, me, picture, which);
      setDone(which === null ? "face.saidNo" : "face.saidYes");
    }
    for (const key of ["pictures", "references"]) void client.invalidateQueries({ queryKey: [key] });
  };
  // What was pressed may be gone, and the keyboard stays with what was said of it.
  useLayoutEffect(() => { if ((told || why) && document.activeElement === document.body) box.current?.focus(); });
  const words = lost ? t("face.lost") : !mark ? named ? t("face.youNamed") : null
    : mark.state === "maybe_you" ? t("face.maybeYou") : mark.state === "confirmed" ? t("face.youSaid")
    : !mark.person ? t("face.noNameHere") : own ? t("face.youKnown") : t("face.known", { name: names([mark.person], true) });
  const claim = mark?.box && (mark.state === "unnamed" || mark.state === "maybe_you");
  return (
    <>
      {/* Heard when another face is picked, for only the panel shows it. */}
      <p className="sr" role="status">{[picked !== undefined && words, told && t(told)].filter(Boolean).join(" ")}</p>
      {(words || told || why) && <section className="offace" ref={box} tabIndex={-1} aria-label={t("face.about")}>
        {words && <p>{words}</p>}
        {told && <p className="small soft">{t(told)}</p>}
        {why}
        {answered && unasked && <Link className="b sm" to="/you" search={{ view: "control" }} onClick={() => facesLed(me.id)}>{t("face.answer")}</Link>}
        {(claim || own) && (
          <div className="saysof">
            {claim && <button type="button" className="b sm" aria-disabled={busy} onClick={() => void tell(mark.id)}>{t("face.me")}</button>}
            {own && <button type="button" className="b sm" aria-disabled={busy} onClick={() => void tell(null)}>{t("face.notMe")}</button>}
          </div>
        )}
        {claim && <p className="small soft">{t("face.meNote")}</p>}
        {/* Only a face that can be picked can be claimed again. */}
        {own && !(framed && mark?.box) && <p className="small soft">{t("face.notMeNote")}</p>}
      </section>}
    </>
  );
}
