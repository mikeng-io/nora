import type { ReactNode } from "react";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import { p } from "./words/common";

/** One thing to choose from a list. */
export function Choice<T extends string>({ label, value, items, onChoose, onOpen, named = false }: { label: string; value: T; items: { value: T; label: string }[]; onChoose: (to: T) => void; onOpen?: () => void; /** Whether what is chosen says what it is of: "Result: any". */ named?: boolean }) {
  return (
    <Select items={items} value={value} onValueChange={(to) => { if (to !== null) onChoose(to); }} onOpenChange={(open) => { if (open) onOpen?.(); }}>
      <SelectTrigger aria-label={label}><SelectValue>{named ? (to: T) => p("table.filter", { of: label, is: items.find((i) => i.value === to)?.label ?? to }) : undefined}</SelectValue></SelectTrigger>
      <SelectContent>{items.map((i) => <SelectItem key={i.value} value={i.value}>{i.label}</SelectItem>)}</SelectContent>
    </Select>
  );
}

/** Whether there is anything to show. A zero is something. */
export const has = (it: ReactNode) => it !== null && it !== undefined && it !== false && it !== "";
/** What is known, by its name; what is not is left out. */
export function Facts({ all }: { all: [string, ReactNode][] }) {
  // Without anything in it, its frame would stand there as a line.
  const said = all.filter(([, value]) => has(value));
  return said.length > 0 && <dl className="told">{said.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
}
