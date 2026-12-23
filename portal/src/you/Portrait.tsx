import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { useState, type CSSProperties } from "react";
import { sampled } from "../api/demo";
import { proposed, type Look } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { COLOURS, EYES, hue, HUES, looks, MOUTHS, SHAPES } from "../shell/looks";
import { Avatar } from "../shell/people";
import { useMe } from "../shell/session";
import { ReadNotice } from "../threads/ReadNotice";

const GIVEN: Look = { hue: null, shape: null, eyes: null, mouth: null };
const PARTS = [
  ["shape", SHAPES.map((one) => [one, `look.shape.${one}`] as const)],
  ["eyes", EYES.map((one) => [one, `look.eyes.${one}`] as const)],
  ["mouth", MOUTHS.map((one) => [one, `look.mouth.${one}`] as const)],
] as const;

/** You, as everyone who may see you does, and how to change it. */
export function Portrait() {
  const me = useMe();
  looks.use();
  const read = useQuery(q.looks);
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const { act, busy, failure } = useAct();
  if (!me) return null;
  const { person } = me;
  const mine = read.data?.payload?.find((c) => c.person === person.id)?.look;
  const look = mine ?? GIVEN;
  // The look sent is the whole of it, so nothing is offered until one's own has been read: a part not read would be wiped.
  const known = !!read.data, held = busy || !known;
  const wear = (next: Look) => void act(async () => {
    const done = await proposed.setLook(next);
    if (done.outcome === "complete") {
      client.setQueryData(q.looks.queryKey, (was) => was && { ...was, payload: [...(was.payload ?? []).filter((c) => c.person !== person.id), { person: person.id, look: next }] });
      void client.invalidateQueries({ queryKey: q.looks.queryKey });
    }
    return done;
  });
  return (
    <section className="portrait" style={{ "--h": hue(person.id) } as CSSProperties}>
      <div className="face-on">
        <Avatar person={person} large />
        <div>
          <h1>{person.name}</h1>
          <p className="soft">{t("you.lede")}</p>
        </div>
        {sampled && <button className="b" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t("look.done") : t("look.change")}</button>}
      </div>
      {sampled && <div className="why" data-open={open} inert={!open}>
        <div className="faces">
          <fieldset>
            <legend>{t("look.colour")}</legend>
            <div className="pick">
              {HUES.map((h, i) => (
                <button key={h} className="hue" style={{ "--h": h } as CSSProperties} aria-label={t(`look.colour.${COLOURS[i]!}`)} title={t(`look.colour.${COLOURS[i]!}`)} aria-pressed={known && hue(person.id) === h} disabled={held} onClick={() => wear({ ...look, hue: h })} />
              ))}
            </div>
          </fieldset>
          {PARTS.map(([part, all]) => (
            <fieldset key={part}>
              <legend>{t(`look.${part}`)}</legend>
              <div className="pick">
                {all.map(([one, name]) => (
                  <button key={one} aria-label={t(name)} title={t(name)} aria-pressed={look[part] === one} disabled={held} onClick={() => wear({ ...look, [part]: one })}>
                    <Avatar person={person} look={{ ...look, [part]: one }} />
                  </button>
                ))}
              </div>
            </fieldset>
          ))}
          {open && <ReadNotice error={read.error} what={t("read.look")} />}
          {failure}
          <div className="end">
            <p className="small soft">{t("look.note")}</p>
            <button className="b q sm" disabled={held || !mine || Object.values(mine).every((v) => v === null)} onClick={() => wear(GIVEN)}><RotateCcw className="i" aria-hidden="true" />{t("look.reset")}</button>
          </div>
        </div>
      </div>}
    </section>
  );
}
