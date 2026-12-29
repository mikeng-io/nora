import { createPaginatedRowModel, createSortedRowModel, rowPaginationFeature, rowSortingFeature, tableFeatures, useTable, type ColumnDef, type RowData, type SortFn } from "@tanstack/react-table";
import { useId, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@portal/ui/table";
import { onPhone } from "../shell/phone";
import { Below } from "./Below";
import { Line, Lines } from "./Line";
import { PanelLink, usePanelNavigate } from "./link";
import { Narrow } from "./Narrow";
import { useOver } from "./over";
import { Facts, has } from "./basics";
import { Finds, inOrder, Over, SortBy, useSorts, type By } from "./sort";
import { useOnward, useView } from "./view";
import { p, pn } from "./words/common";

/** How many rows a page of a table has. */
export const PAGE = 25;

/** What every row has in one column. */
export type Column<Row> = {
  id: string;
  /** What stands over it, with the unit of a number in it. */
  name: string;
  /** What a row has there. Nothing means that it doesn't apply to this row, and a zero is something; what is not known is to be said. */
  cell: (row: Row) => ReactNode;
  /** The column that a row goes by: it heads the row, leads to its page, and is all of it on a phone. Without one marked it is the first. */
  names?: true;
  number?: boolean;
  /** What the rows are put in order by. A number begins with the largest, and so does what is marked `down`, such as a day. Only of a table that is here whole. */
  by?: (row: Row) => string | number | null | undefined;
  down?: boolean;
  /** Not there where the window has no room for all of them. The row's own page tells it. */
  wide?: boolean;
  /** There only while a row in sight has something in it. */
  rare?: boolean;
};

/** One page of a list that Nora serves in parts. It stands as she put it: put in order here, the largest would be the largest of these alone. */
export type Part<Row> = { rows: Row[]; /** Which page it is, the first being 1. */ page: number; onPage: (to: number) => void; /** Whether there is one after it. */ more: boolean };

type Asks<Row> = {
  /** What the table is of, for whoever hears it. */
  label: string;
  columns: Column<Row>[];
  id: (row: Row) => string;
  /** The page of one row, if it has one. */
  to?: (row: Row) => string | undefined;
  /** Beside its name: a mark before it, and what more there is to say below it. */
  mark?: (row: Row) => ReactNode;
  says?: (row: Row) => ReactNode;
  /** The same row on a phone: one line below its name, and how it stands at the right. */
  short: (row: Row) => { says?: ReactNode; value?: ReactNode };
  /** What rows that follow each other have in common, such as their day. It stands over them, and again where a page begins among them. Null: the row has it in common with none. */
  group?: (row: Row) => { id: string | number; name: ReactNode } | null;
  /** What narrows it, each thing once, and how many of them hold. */
  filters?: { controls: ReactNode; chosen: number; onClear: () => void };
  /** The box that finds a row by what is typed. */
  find?: { label: string; value: string; onFind: (to: string) => void };
  /** What the rows come to. Of a table that is narrowed and here whole it is by itself how many there are. */
  count?: ReactNode;
  /** What stands in its place while there is nothing at all. */
  empty?: ReactNode;
  busy?: boolean;
  /** One of several tables of a page. How it stands is then not in the address, which has room for one. */
  alone?: boolean;
} & ({ /** All there are. */ rows: Row[]; part?: undefined } | { part: Part<Row>; rows?: undefined });

const features = tableFeatures({ rowSortingFeature, rowPaginationFeature, sortedRowModel: createSortedRowModel(), paginatedRowModel: createPaginatedRowModel() });
const compared: SortFn<typeof features, RowData> = (a, b, id) => {
  const x = a.getValue(id), y = b.getValue(id);
  return typeof x === "number" && typeof y === "number" ? x - y : inOrder().compare(String(x), String(y));
};
const none: never[] = [];
/** The page of a table, in the address or for one beside another on this page alone. Turning it is a step of its own, so the way back leads to the page before. */
export function usePage(alone = false): [number, (to: number) => void] {
  const [view, show] = useView(), [own, setOwn] = useState(1), asked = Number(view.page);
  return alone ? [own, setOwn] : [Number.isSafeInteger(asked) && asked > 0 ? asked : 1, (to) => show({ page: to > 1 ? to : undefined }, true)];
}
/** Begins a table at its first page again once it is ordered or narrowed otherwise. What does so in the address has that turned back by itself (view.ts), and a step to another address is no choice made here. */
function useFirst([page, turn]: ReturnType<typeof usePage>, alone: boolean, by: unknown[]) {
  const [{ page: _, over: __, ...view }, show] = useView(), address = JSON.stringify(view), is = JSON.stringify(by), was = useRef({ address, is });
  useLayoutEffect(() => {
    const chosen = was.current.is !== is && (alone || was.current.address === address);
    was.current = { address, is };
    if (chosen && page > 1) (alone ? turn(1) : show({}));
  });
}
const OWN = "a, button, input, select, textarea, label, summary, [role=switch], [role=checkbox], [role=radio], [role=combobox], [role=option], [role=menuitem]";
/** Whether a press on a row means its page. What is in the row is pressed by itself, and so is what it opened elsewhere; text that is chosen is no press; and with a key or another button the link alone does what the browser does with it. */
const leads = (e: MouseEvent<HTMLElement>) => !e.defaultPrevented && e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) && e.currentTarget.contains(e.target as Node) && !(e.target as Element).closest(OWN) && getSelection()?.isCollapsed !== false;

/** Every table of the panel: a real one, whose heading stays in sight, whose rows each lead to their own page, and which says by itself how it is ordered. On a phone it is a list of the same rows. */
export function DataTable<Row extends RowData>({ label, columns, rows, part, id, to, mark, says, short, group, filters, find, count, empty, busy = false, alone = false }: Asks<Row>) {
  const bys = useMemo(() => (part ? [] : columns.flatMap(({ by, id, name, number, down }): By[] => (by ? [{ by: id, name, down: down ?? number }] : []))), [columns, !part]);
  const sorts = useSorts(bys, alone), { sort } = sorts, phone = onPhone.use(), sheet = useOver(), top = useRef<HTMLDivElement>(null), go = usePanelNavigate(), onward = useOnward();
  // Of several tables each has a name of its own for what it opens, for the same thing can be a row of two.
  const mine = useId().replace(/\W/g, ""), own = (what: string) => (alone ? `${mine}-${what}` : what);
  const all = part?.rows ?? rows ?? none, chosen = filters?.chosen ?? 0, typed = find?.value.trim() ?? "", narrowed = chosen > 0 || !!typed, [asked, setPage] = usePage(alone);
  useFirst([asked, setPage], alone, [sort, typed, chosen, narrowed && !part && all.length]);
  const pages = part ? part.page + Number(part.more) : Math.max(1, Math.ceil(all.length / PAGE)), page = part?.page ?? Math.min(asked, pages);
  const defs = useMemo(() => columns.map(({ id, by }): ColumnDef<typeof features, Row> => ({ id, accessorFn: (row) => { const is = by?.(row); return is === "" || is === null || Number.isNaN(is) ? undefined : is; }, sortFn: compared as SortFn<typeof features, Row>, sortUndefined: "last" })), [columns]);
  const table = useTable({
    features, columns: defs, data: all, getRowId: id, autoResetPageIndex: false, manualSorting: !!part, manualPagination: !!part, pageCount: pages,
    state: { sorting: sort ? [{ id: sort.by, desc: sort.down }] : [], pagination: { pageIndex: page - 1, pageSize: PAGE } },
  });
  const seen = table.getRowModel().rows.map((row) => row.original), shown = columns.filter((c) => !c.rare || seen.some((row) => has(c.cell(row)))), named = columns.find((c) => c.names) ?? columns[0]!;
  // What has them in common are rows as they stand by themselves. Put in another order, they are one after the other for another reason.
  const groups = seen.reduce<{ is: ReturnType<NonNullable<typeof group>> | null; of: Row[] }[]>((all, row) => { const is = (!sort && group?.(row)) || null, last = all.at(-1); if (last && last.is?.id === is?.id) last.of.push(row); else all.push({ is, of: [row] }); return all; }, []);
  const orders = bys.length > 0 && all.length > 1, clear = <Button variant="ghost" onClick={() => { if (typed) find!.onFind(""); if (chosen) filters!.onClear(); }}>{p(!typed ? "table.clearFilters" : chosen ? "table.clear" : "table.clearFind")}</Button>;
  const told = count ?? (narrowed && !part && pn("table.found", all.length)), turn = (next: number) => {
    // One in the address is a step, and that begins at the top of its table by itself (../router.tsx).
    if (alone) top.current?.scrollIntoView({ block: "start" });
    (part?.onPage ?? setPage)(next);
  };
  const bar = phone
    ? (filters || orders) && <Narrow id={own("filters")} name={p(!filters ? "sort.by" : orders ? "table.filtersAndOrder" : "table.filters")} chosen={chosen + Number(!!sort)} onClear={() => { filters?.onClear(); sorts.to(null); }}>{filters?.controls}{orders && <SortBy of={bys} sorts={sorts} />}</Narrow>
    : <>{filters?.controls}{chosen > 0 && seen.length > 0 && clear}</>;
  const words = typed ? p(chosen ? "table.notFoundHere" : "table.notFound", { typed }) : p("table.none");
  return (
    <div className="dt" ref={top} data-in-address={!alone || undefined}>
      {find ? <Finds {...find} says={told}>{bar}</Finds> : (filters || count || (phone && orders)) && <div className="cp-find">{bar}<span className="small soft" role="status">{told}</span></div>}
      <div className="dt-rows" aria-busy={busy}>{!seen.length ? (narrowed ? <div className="cp-empty"><p>{words}</p>{clear}</div> : empty)
        : phone ? groups.map(({ is, of }) => (
          <Lines key={is?.id ?? ""} title={is?.name} label={is ? undefined : label}>{of.map((row) => {
            const at = to?.(row), key = own(id(row)), { says, value } = short(row), name = named.cell(row);
            return <li key={key}><Line name={name} media={mark?.(row)} says={says} value={value} {...(at ? { to: at } : { onOpen: () => sheet.to(key) })} />{!at && <Below id={key} title={name} sheet={sheet}><Facts all={shown.filter((c) => c !== named).map((c) => [c.name, c.cell(row)])} /></Below>}</li>;
          })}</Lines>
        ))
        : <Table>
          <caption className="sr">{label}</caption>
          <TableHeader><TableRow>{shown.map(({ id, name, number, wide }) => {
            const by = orders && bys.find((x) => x.by === id);
            return <TableHead key={id} scope="col" data-number={number || undefined} data-wide={wide || undefined} aria-sort={by && sort?.by === id ? (sort.down ? "descending" : "ascending") : undefined}>{by ? <Over of={by} sorts={sorts} says={false} /> : name}</TableHead>;
          })}</TableRow></TableHeader>
          {groups.map(({ is, of }) => (
            <TableBody key={is?.id ?? ""}>
              {is && <TableRow data-group><TableHead scope="rowgroup" colSpan={shown.length}>{is.name}</TableHead></TableRow>}
              {of.map((row) => {
                const at = to?.(row);
                return <TableRow key={id(row)} data-leads={at ? true : undefined} onClick={at ? (e) => { if (leads(e)) void go(at, onward); } : undefined}>{shown.map((c) => {
                  const cell = c.cell(row), of = { "data-number": c.number || undefined, "data-wide": c.wide || undefined };
                  if (c === named) return <TableHead key={c.id} scope="row" data-names><div>{mark?.(row)}<span>{at ? <PanelLink to={at} {...onward}>{cell}</PanelLink> : <b>{cell}</b>}{says && has(says(row)) && <> <span className="soft">{says(row)}</span></>}</span></div></TableHead>;
                  return <TableCell key={c.id} {...of}>{has(cell) ? cell : <span className="sr">{p("table.notThis")}</span>}</TableCell>;
                })}</TableRow>;
              })}
            </TableBody>
          ))}
        </Table>}</div>
      {pages > 1 && <nav className="dt-pages" aria-label={p("table.pages", { of: label })}>
        <Button variant="outline" focusableWhenDisabled disabled={page <= 1} onClick={() => turn(page - 1)}>{p(part ? "table.newer" : "table.before")}</Button>
        <span className="small soft">{seen.length > 0 && p(part ? "table.place" : "table.placeOf", { from: (page - 1) * PAGE + 1, to: (page - 1) * PAGE + seen.length, of: all.length })}</span>
        <Button variant="outline" focusableWhenDisabled disabled={page >= pages} onClick={() => turn(page + 1)}>{p(part ? "table.older" : "table.next")}</Button>
      </nav>}
    </div>
  );
}
