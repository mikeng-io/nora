import { Check } from "lucide-react";
import type { ReactNode } from "react";
import { RadioGroup, RadioGroupItem } from "@portal/ui/radio-group";
import { Switch } from "@portal/ui/switch";
import { t } from "../i18n";
import { Below } from "./Below";
import { Line } from "./Line";
import type { Sheet } from "./over";
import { p } from "./words";

/** One of a few that can be chosen, with what it means. */
export type Means<T extends string> = { value: T; name: string; note: string };
/** What was given to somebody in one place, or to look after one by, as a row on a phone: what it is of and what holds, which is never what is only meant. It opens to all that is known of it, and to what can be chosen instead. */
export function Placed<T extends string>({ id, name, holds, says, about, sheet, saved, deep = 0, choices, value, onChoose, turn, onTurn, off = false, asks }: {
  id: string; name: string; holds: ReactNode; says?: ReactNode; /** What stands below what holds, once it is open. */ about: ReactNode;
  sheet: Sheet; /** What is said of the last one once it is done. */ saved: ReactNode; /** How far in it lies. */ deep?: number;
  choices?: Means<T>[] | undefined; value?: T | null; onChoose?: (to: T) => void; /** Of what is given or not and nothing between, whether it is, and whether it is meant to be. */ turn?: { is: boolean; meant: boolean } | undefined; onTurn?: (to: boolean) => void; off?: boolean;
  /** What follows from what was chosen, with the way to save it. */ asks: ReactNode;
}) {
  const label = `at-${id}`, open = sheet.open === id, flag = (on: boolean, more: object) => <Switch nativeButton render={<button type="button" />} {...more} readOnly={sheet.held} disabled={off} checked={on} onCheckedChange={(to) => { onTurn!(to); if (!open) sheet.to(id); }} />;
  return (
    <li data-at={id} style={deep ? { paddingLeft: deep * 16 } : undefined}>
      <Line name={name} onOpen={() => sheet.to(id)} says={<><span role="status" className="cp-said">{saved && <span className="st sent"><Check aria-hidden="true" />{p("do.saved")}</span>}</span>{saved && saved !== true ? saved : says}</>} value={!turn && holds}>{turn && flag(turn.is, { "aria-label": name })}</Line>
      <Below id={id} title={<span id={label}>{name}</span>} sheet={sheet}>
        <div className="cp-change-it">
          {about}
          {turn ? <label className="cp-way-of cp-turn"><span className={turn.meant ? "st" : "st soft"}>{t(turn.meant ? "manage.yes" : "manage.no")}</span>{flag(turn.meant, { "aria-labelledby": label })}</label> : choices ? (
            <RadioGroup aria-labelledby={label} className="cp-any" readOnly={sheet.held} value={value ?? ""} onValueChange={(to) => onChoose!(to as T)}>
              {choices.map((c) => <label key={c.value} className="cp-way-of"><RadioGroupItem value={c.value} /><span>{c.name}<span className="small soft">{c.note}</span></span></label>)}
            </RadioGroup>
          ) : <p><strong>{holds}</strong></p>}
          {asks}
        </div>
      </Below>
    </li>
  );
}
