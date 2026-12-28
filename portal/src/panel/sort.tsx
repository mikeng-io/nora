import { ArrowDown, ArrowUp, ChevronsUpDown, Search } from "lucide-react";
import { useState, type ReactNode } from "react";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@portal/ui/input-group";
import { inLanguage } from "../i18n";
import { Choice } from "./basics";
import { useView } from "./view";
import { p } from "./words/common";

/** By which column a list stands, and whether from its other end. Null is the order it has by itself. */
export type Sort = { by: string; down: boolean } | null;
/** A column that a list can stand by. A number begins with the largest and a date with the newest, for that is what is looked for. */
export type By = { by: string; name: string; down?: boolean | undefined };
type Sorts = { sort: Sort; press: (of: By) => void; to: (sort: Sort) => void };

const written = (sort: Sort) => (sort ? `${sort.down ? "-" : ""}${sort.by}` : undefined);
const read = (text: string | undefined): Sort => (text ? { by: text.replace(/^-/, ""), down: text.startsWith("-") } : null);
/** How a list stands, in the page's address or, for one beside another, on this page alone. */
export function useSorts(of: By[], alone = false): Sorts {
  const [view, show] = useView(), [own, setOwn] = useState<Sort>(null), asked = alone ? own : read(view.sort), sort = of.some((x) => x.by === asked?.by) ? asked : null, to = (next: Sort) => (alone ? setOwn(next) : show({ sort: written(next) }));
  // Pressed once more it stands the other way round, and after that by itself again.
  return { sort, to, press: ({ by, down = false }) => to(sort?.by !== by ? { by, down } : sort.down === down ? { by, down: !down } : null) };
}
/** How names are put in order in the reader's language: a number in one by what it is, and a small letter like a large one. */
export const inOrder = inLanguage((l) => new Intl.Collator(l, { numeric: true, sensitivity: "base" }));
/** What has no value in that column stands last, whichever way round. */
export function sorted<T>(all: T[], sort: Sort, value: (of: T, by: string) => string | number | null | undefined): T[] {
  if (!sort) return all;
  const { compare } = inOrder();
  return all.map((of) => [of, value(of, sort.by) ?? null] as const).sort(([, a], [, b]) => (a === null || b === null ? Number(a === null) - Number(b === null) : (typeof a === "number" && typeof b === "number" ? a - b : compare(String(a), String(b))) * (sort.down ? -1 : 1))).map(([of]) => of);
}

/** The name over a column, which its rows can be put in order by. */
export function Over({ of, sorts: { sort, press }, says = true }: { of: By; sorts: Sorts; /** Whether how it stands is said here: a table says it of its column. */ says?: boolean }) {
  const on = sort?.by === of.by, Mark = !on ? ChevronsUpDown : sort.down ? ArrowDown : ArrowUp;
  return <button type="button" className="cp-by" data-on={on || undefined} onClick={() => press(of)}>{of.name}<Mark aria-hidden="true" />{on && says && <span className="sr"> {p(sort.down ? "sort.down" : "sort.up")}</span>}</button>;
}
const SELF = "self";
/** The same for a page that has no room for columns. */
export const SortBy = ({ of, sorts: { sort, to } }: { of: By[]; sorts: Sorts }) => (
  <div className="cp-sorts"><Choice named label={p("sort.by")} value={sort?.by ?? SELF} onChoose={(by) => to(by === SELF ? null : { by, down: of.find((x) => x.by === by)!.down ?? false })} items={[{ value: SELF, label: p("sort.self") }, ...of.map(({ by, name }) => ({ value: by, label: name }))]} /></div>
);

/** With more than this in it a list has a box to find one. */
export const MANY = 6;
/** Finds some of a list by what is typed, and says how many. */
export const Finds = ({ label, value, onFind, says, children }: { label: string; value: string; onFind: (to: string) => void; says?: ReactNode; children?: ReactNode }) => (
  <div className="cp-find">
    <InputGroup>
      <InputGroupAddon><Search className="i" aria-hidden="true" /></InputGroupAddon>
      <InputGroupInput type="search" aria-label={label} placeholder={label} maxLength={64} value={value} onChange={(e) => onFind(e.target.value)} />
    </InputGroup>
    {children}
    <span className="small soft" role="status">{says}</span>
  </div>
);
/** Whether every word that was typed is in one of its names. */
export const named = (typed: string, ...names: (string | null | undefined)[]) => { const all = names.filter(Boolean).join(" ").toLowerCase(); return typed.trim().toLowerCase().split(/\s+/).every((word) => all.includes(word)); };
