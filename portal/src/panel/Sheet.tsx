import { useState, type ReactNode } from "react";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@portal/ui/table";
import { onPhone } from "../shell/phone";
import { Below } from "./Below";
import { Line } from "./Line";
import { Facts } from "./parts";
import { Over, SortBy, sorted, type By, type useSorts } from "./sort";

/** What every row has in this column, and whether that is a number. `by`: the rows can be put in its order. */
type Column = { name: string; number?: boolean; by?: string };
type Cells = { id: string; cells: ReactNode[]; /** How it is told in one row on a phone, beside the last of its cells: by what name, what more, and the page where it leads. Without a page all its cells open from below. */ short?: { name: string; says?: ReactNode; to?: string }; /** What each column is put in order by, by its `by`. */ is?: Record<string, string | number | null> };
/** A table that has all its columns wherever there is room for them. On a narrow page each row is a block of its own, in which every value says what it is. */
export function Sheet({ label, columns, rows, sorts }: { label: string; columns: Column[]; rows: Cells[]; sorts?: ReturnType<typeof useSorts> }) {
  const all = sorts ? sorted(rows, sorts.sort, (row, by) => row.is?.[by]) : rows, bys = byOf(columns);
  const phone = onPhone.use(), [open, setOpen] = useState<string | null>(null), one = all.find((r) => r.id === open);
  if (phone && all.every((r) => r.short)) return (
    <div className="cp-sheet">
      {sorts && rows.length > 1 && <SortBy of={bys} sorts={sorts} />}
      <ul className="cp-lines" aria-label={label}>{all.map(({ id, cells, short }) => <li key={id}><Line name={short!.name} says={short!.says} value={cells.at(-1)} {...(short!.to ? { to: short!.to } : { onOpen: () => setOpen(id) })} /></li>)}</ul>
      <Below title={one?.short!.name} open={!!one} onOpen={(is) => { if (!is) setOpen(null); }}>{one && <Facts all={columns.slice(1).map((c, i) => [c.name, one.cells[i + 1]])} />}</Below>
    </div>
  );
  return (
    <div className="cp-sheet">
      {sorts && rows.length > 1 && <SortBy of={bys} sorts={sorts} />}
      <Table aria-label={label} role="table">
        <TableHeader role="rowgroup"><TableRow role="row">{columns.map((c) => {
          const by = sorts && bys.find((x) => x.by === c.by);
          return <TableHead key={c.name} role="columnheader" scope="col" data-number={c.number || undefined} aria-sort={by && sorts.sort?.by === c.by ? (sorts.sort!.down ? "descending" : "ascending") : undefined}>{by ? <Over of={by} sorts={sorts} says={false} /> : c.name}</TableHead>;
        })}</TableRow></TableHeader>
        <TableBody role="rowgroup">
          {all.map(({ id, cells }) => (
            <TableRow key={id} role="row">
              {cells.map((cell, i) => (i === 0
                ? <TableHead key={i} role="rowheader" scope="row">{cell}</TableHead>
                : <TableCell key={i} role="cell" data-number={columns[i]!.number || undefined} data-name={columns[i]!.name}>{cell && <span>{cell}</span>}</TableCell>))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
/** The columns that a table can stand by, as useSorts takes them. */
export const byOf = (columns: Column[]) => columns.flatMap(({ by, name, number }): By[] => (by ? [{ by, name, down: number }] : []));
