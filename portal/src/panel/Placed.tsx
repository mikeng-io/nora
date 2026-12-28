import { Check } from "lucide-react";
import type { ReactNode } from "react";
import { RadioGroup, RadioGroupItem } from "@portal/ui/radio-group";
import { Switch } from "@portal/ui/switch";
import { Below } from "./Below";
import { Line } from "./Line";
import { p } from "./words";

/** One of a few that can be chosen, with what it means. */
export type Means<T extends string> = { value: T; name: string; note: string };
/** What was given to somebody in one place, or to look after one by, as a row on a phone: what it is of and what holds. It opens to all that is known of it, and to what can be chosen instead. */
export function Placed<T extends string>({ id, name, holds, says, about, open, held, saved, deep = 0, choices, value, onChoose, turn, onTurn, off = false, onOpen, onLeave, asks }: {
  id: string; name: string; holds: ReactNode; says?: ReactNode; /** What stands below what holds, once it is open. */ about: ReactNode;
  open: boolean; /** Whether a change is on its way. */ held: boolean; /** What is said of the last one once it is done. */ saved: ReactNode; /** How far in it lies. */ deep?: number;
  choices?: Means<T>[] | undefined; value?: T | null; onChoose?: (to: T) => void; /** Of what is given or not and nothing between, whether it is. */ turn?: boolean | undefined; onTurn?: (to: boolean) => void; off?: boolean;
  onOpen: () => void; onLeave: () => void; /** What follows from what was chosen, with the way to save it. */ asks: ReactNode;
}) {
  const label = `at-${id}`, flag = (more: object) => <Switch nativeButton render={<button type="button" />} {...more} readOnly={held} disabled={off} checked={turn!} onCheckedChange={(to) => { onTurn!(to); if (!open) onOpen(); }} />;
  return (
    <li data-at={id} style={deep ? { paddingLeft: deep * 16 } : undefined}>
      <Line name={name} onOpen={onOpen} says={<><span role="status" className="cp-said">{saved && <span className="st sent"><Check aria-hidden="true" />{p("do.saved")}</span>}</span>{saved && saved !== true ? saved : says}</>} value={turn === undefined && holds}>{turn !== undefined && flag({ "aria-label": name })}</Line>
      <Below title={<span id={label}>{name}</span>} open={open} held={held} onOpen={(to) => { if (to) onOpen(); else onLeave(); }}>
        <div className="cp-change-it">
          {about}
          {turn !== undefined ? <label className="cp-way-of cp-turn"><span>{holds}</span>{flag({ "aria-labelledby": label })}</label> : choices ? (
            <RadioGroup aria-labelledby={label} className="cp-any" readOnly={held} value={value ?? ""} onValueChange={(to) => onChoose!(to as T)}>
              {choices.map((c) => <label key={c.value} className="cp-way-of"><RadioGroupItem value={c.value} /><span>{c.name}<span className="small soft">{c.note}</span></span></label>)}
            </RadioGroup>
          ) : <p><strong>{holds}</strong></p>}
          {asks}
        </div>
      </Below>
    </li>
  );
}
