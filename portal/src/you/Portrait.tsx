import { RotateCcw } from "lucide-react";
import { useState, type CSSProperties } from "react";
import { proposed, type Look } from "../api/proposed";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { EYES, hue, HUES, looks, MOUTHS, SHAPES } from "../shell/looks";
import { Avatar } from "../shell/people";
import { useMe } from "../shell/session";

const GIVEN: Look = { hue: null, shape: null, eyes: null, mouth: null };
const PARTS = [["shape", SHAPES], ["eyes", EYES], ["mouth", MOUTHS]] as const;

/** You, as everyone who may see you does, and how to change it. */
export function Portrait() {
  const me = useMe();
  const chosen = looks.use();
  const [open, setOpen] = useState(false);
  const { act, busy, failure } = useAct();
  if (!me) return null;
  const { person } = me;
  const look = chosen.get(person.id) ?? GIVEN;
  const wear = (next: Look) => void act(() => proposed.setLook(next));
  return (
    <section className="portrait" style={{ "--h": hue(person.id) } as CSSProperties}>
      <div className="face-on">
        <Avatar person={person} large />
        <div>
          <h1>{person.name}</h1>
          <p className="soft">{t("you.lede")}</p>
        </div>
        <button className="b" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t("look.done") : t("look.change")}</button>
      </div>
      <div className="why" data-open={open} inert={!open}>
        <div className="faces">
          <fieldset>
            <legend>{t("look.colour")}</legend>
            <div className="pick">
              {HUES.map((h, i) => (
                <button key={h} className="hue" style={{ "--h": h } as CSSProperties} aria-label={t("look.colourN", { n: i + 1 })} aria-pressed={hue(person.id) === h} disabled={busy} onClick={() => wear({ ...look, hue: h })} />
              ))}
            </div>
          </fieldset>
          {PARTS.map(([part, all]) => (
            <fieldset key={part}>
              <legend>{t(`look.${part}`)}</legend>
              <div className="pick">
                {all.map((one, i) => (
                  <button key={one} aria-label={t(`look.${part}N`, { n: i + 1 })} aria-pressed={look[part] === one} disabled={busy} onClick={() => wear({ ...look, [part]: one })}>
                    <Avatar person={person} look={{ ...look, [part]: one }} />
                  </button>
                ))}
              </div>
            </fieldset>
          ))}
          {failure}
          <div className="end">
            <p className="small soft">{t("look.note")}</p>
            <button className="b q sm" disabled={busy || !chosen.has(person.id)} onClick={() => wear(GIVEN)}><RotateCcw className="i" aria-hidden="true" />{t("look.reset")}</button>
          </div>
        </div>
      </div>
    </section>
  );
}
