import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { useState, type CSSProperties } from "react";
import type { Done } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { COLOURS, EYES, hue, HUES, looks, MOUTHS, SHAPES, type Look } from "../shell/looks";
import { Avatar } from "../shell/people";
import { useMe } from "../shell/session";
import { ReadNotice } from "../threads/ReadNotice";
import { Button } from "@portal/ui/button";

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
  const read = useQuery(q.people);
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const { act, busy, failure } = useAct();
  if (!me) return null;
  const { person } = me;
  const own = read.data?.payload?.items.find((p) => p.id === person.id), mine = own?.look ?? null;
  const look = mine ?? GIVEN;
  // The look sent is the whole of it, so nothing is offered until one's own has been read: a part not read would be wiped.
  const known = !!own, bare = !mine || Object.values(mine).every((v) => v === null);
  const show = (worn: Look | null) => client.setQueryData(q.people.queryKey, (was) => was?.payload ? { ...was, payload: { ...was.payload, items: was.payload.items.map((p) => (p.id === person.id ? { ...p, look: worn } : p)) } } : was);
  // A press while one is on its way is ignored, not disabled: a disabled button would lose the keyboard.
  const wear = (next: Look) => void (busy || act(async (who) => {
    // A read that is going on would put the old one back over the choice.
    await client.cancelQueries({ queryKey: q.people.queryKey });
    show(next);
    let done: Done | undefined;
    try {
      return (done = await submit("/v1/management/operations", who, { kind: "profile", look: next }));
    } finally {
      if (done?.outcome !== "complete") show(mine);
      void client.invalidateQueries({ queryKey: q.people.queryKey });
    }
  }));
  return (
    <section className="portrait" style={{ "--h": hue(person.id) } as CSSProperties}>
      <div className="face-on">
        <Avatar person={person} large />
        <div>
          <h1>{person.name}</h1>
          <p className="soft">{t("you.lede")}</p>
        </div>
        <Button variant="secondary" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t("look.done") : t("look.change")}</Button>
      </div>
      <div className="why" data-open={open} inert={!open}>
        <div className="faces">
          <fieldset>
            <legend>{t("look.colour")}</legend>
            <div className="pick">
              {HUES.map((h, i) => (
                <button key={h} className="hue" style={{ "--h": h } as CSSProperties} aria-label={t(`look.colour.${COLOURS[i]!}`)} title={t(`look.colour.${COLOURS[i]!}`)} aria-pressed={known && hue(person.id) === h} disabled={!known} aria-disabled={busy || undefined} onClick={() => wear({ ...look, hue: h })} />
              ))}
            </div>
          </fieldset>
          {PARTS.map(([part, all]) => (
            <fieldset key={part}>
              <legend>{t(`look.${part}`)}</legend>
              <div className="pick">
                {all.map(([one, name]) => (
                  <button key={one} aria-label={t(name)} title={t(name)} aria-pressed={look[part] === one} disabled={!known} aria-disabled={busy || undefined} onClick={() => wear({ ...look, [part]: one })}>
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
            <Button variant="ghost" size="sm" disabled={!known} aria-disabled={busy || bare || undefined} onClick={() => bare || wear(GIVEN)}><RotateCcw className="i" aria-hidden="true" />{t("look.reset")}</Button>
          </div>
        </div>
      </div>
    </section>
  );
}
