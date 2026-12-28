import { createPaginatedRowModel, createSortedRowModel, rowPaginationFeature, rowSortingFeature, tableFeatures, useTable, type ColumnDef, type RowData, type SortFn } from "@tanstack/react-table";
import { Link } from "@tanstack/react-router";
import { useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@portal/ui/table";
import { language } from "../i18n";
import { onPhone } from "../shell/phone";
import { Below } from "./Below";
import { Line, Lines } from "./Line";
import { Narrow } from "./Narrow";
import { useOver } from "./over";
import { Facts } from "./parts";
import { Finds, Over, SortBy, useSorts, type By } from "./sort";
import { useView } from "./view";
import { p, pn } from "./words";

/** How many rows a page of a table has. */
export const PAGE = 25;

/** What every row has in one column. */
export type Column<Row> = {
  id: string;
  /** What stands over it, with the unit of a number in it. */
  name: string;
  /** What a row has there. Nothing means that it doesn't apply to this row; what is not known is to be said. */
  cell: (row: Row) => ReactNode;
  /** The column that a row goes by, which exactly one is: it heads the row, leads to its page, and is all of it on a phone. */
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
  /** What rows that follow each other have in common, such as their day. It stands over them. */
  group?: (row: Row) => { id: string | number; name: ReactNode };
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
const inOrder: SortFn<typeof features, never> = (a, b, id) => {
  const x = a.getValue(id), y = b.getValue(id);
  return typeof x === "number" && typeof y === "number" ? x - y : new Intl.Collator(language.get(), { numeric: true, sensitivity: "base" }).compare(String(x), String(y));
};
const none: never[] = [];
/** The page of a table, in the address or for one beside another on this page alone. */
export function usePage(alone = false): [number, (to: number) => void] {
  const [view, show] = useView(), [own, setOwn] = useState(1), asked = Number(view.page);
  return alone ? [own, setOwn] : [Number.isSafeInteger(asked) && asked > 0 ? asked : 1, (to) => show({ page: to > 1 ? to : undefined })];
}
/** All of a row is pressed for what its name leads to. The link alone is what a keyboard and a screen reader have, and what else is in the row is pressed by itself. */
function follow(e: MouseEvent<HTMLTableRowElement>) {
  if ((e.target as Element).closest("a, button, input, label") || getSelection()?.isCollapsed === false) return;
  e.currentTarget.querySelector<HTMLElement>("[data-names] a")?.dispatchEvent(new window.MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: e.ctrlKey, metaKey: e.metaKey, shiftKey: e.shiftKey }));
}

/** Every table of the panel: a real one, whose heading stays in sight, whose rows each lead to their own page, and which says by itself how it is ordered. On a phone it is a list of the same rows. */
export function DataTable<Row extends RowData>({ label, columns, rows, part, id, to, mark, says, short, group, filters, find, count, empty, busy = false, alone = false }: Asks<Row>) {
  const bys = useMemo(() => (part ? [] : columns.flatMap(({ by, id, name, number, down }): By[] => (by ? [{ by: id, name, down: down ?? number }] : []))), [columns, !part]);
  const sorts = useSorts(bys, alone), { sort } = sorts, [asked, setPage] = usePage(alone), phone = onPhone.use(), sheet = useOver(), top = useRef<HTMLDivElement>(null);
  const all = part?.rows ?? rows ?? none, pages = part ? part.page + Number(part.more) : Math.max(1, Math.ceil(all.length / PAGE)), page = part?.page ?? Math.min(asked, pages);
  const defs = useMemo(() => columns.map(({ id, by }): ColumnDef<typeof features, Row> => ({ id, accessorFn: (row) => by?.(row) ?? undefined, sortFn: inOrder as never, sortUndefined: "last" })), [columns]);
  const table = useTable({
    features, columns: defs, data: all, getRowId: id, autoResetPageIndex: false, manualSorting: !!part, manualPagination: !!part, pageCount: pages,
    state: { sorting: sort ? [{ id: sort.by, desc: sort.down }] : [], pagination: { pageIndex: page - 1, pageSize: PAGE } },
  });
  const seen = table.getRowModel().rows.map((row) => row.original), shown = columns.filter((c) => !c.rare || seen.some((row) => c.cell(row))), named = columns.find((c) => c.names)!;
  // What has them in common are rows as they stand by themselves. Put in another order, they are one after the other for another reason.
  const groups = seen.reduce<{ is: ReturnType<NonNullable<typeof group>> | null; of: Row[] }[]>((all, row) => { const is = (!sort && group?.(row)) || null, last = all.at(-1); if (last && last.is?.id === is?.id) last.of.push(row); else all.push({ is, of: [row] }); return all; }, []);
  const chosen = filters?.chosen ?? 0, narrowed = chosen > 0 || !!find?.value.trim(), clear = filters && <Button variant="ghost" onClick={filters.onClear}>{p("did.clear")}</Button>, orders = bys.length > 0 && all.length > 1;
  const told = count ?? (narrowed && !part && pn("table.found", all.length)), turn = (next: number) => { (part?.onPage ?? setPage)(next); top.current?.scrollIntoView({ block: "start" }); };
  const bar = phone
    ? (filters || orders) && <Narrow chosen={chosen + Number(!!sort)} onClear={() => { filters?.onClear(); sorts.to(null); }}>{filters?.controls}{orders && <SortBy of={bys} sorts={sorts} />}</Narrow>
    : <>{filters?.controls}{chosen > 0 && clear}</>;
  return (
    <div className="dt" ref={top}>
      {find ? <Finds {...find} says={told}>{bar}</Finds> : (filters || count || (phone && orders)) && <div className="cp-find">{bar}<span className="small soft" role="status">{told}</span></div>}
      {!seen.length ? (narrowed ? <div className="cp-empty"><p>{p("did.none")}</p>{phone && chosen > 0 && clear}</div> : empty)
        : phone ? <div aria-busy={busy}>{groups.map(({ is, of }) => (
          <Lines key={is?.id ?? ""} title={is?.name} label={is ? undefined : label}>{of.map((row) => {
            const at = to?.(row), key = id(row), { says, value } = short(row), name = named.cell(row);
            return <li key={key}><Line name={name} media={mark?.(row)} says={says} value={value} {...(at ? { to: at } : { onOpen: () => sheet.to(key) })} />{!at && <Below id={key} title={name} sheet={sheet}><Facts all={shown.filter((c) => c !== named).map((c) => [c.name, c.cell(row)])} /></Below>}</li>;
          })}</Lines>
        ))}</div>
        : <Table aria-busy={busy}>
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
                return <TableRow key={id(row)} data-leads={at ? true : undefined} onClick={at ? follow : undefined}>{shown.map((c) => {
                  const cell = c.cell(row), of = { "data-number": c.number || undefined, "data-wide": c.wide || undefined };
                  if (c === named) return <TableHead key={c.id} scope="row" data-names><div>{mark?.(row)}<span>{at ? <Link to={at as never} search={true as never}>{cell}</Link> : <b>{cell}</b>}{says && <> <span className="soft">{says(row)}</span></>}</span></div></TableHead>;
                  return <TableCell key={c.id} {...of}>{cell || <span className="sr">{p("table.notThis")}</span>}</TableCell>;
                })}</TableRow>;
              })}
            </TableBody>
          ))}
        </Table>}
      {pages > 1 && <nav className="dt-pages" aria-label={p("table.pages", { of: label })}>
        <Button variant="outline" focusableWhenDisabled disabled={page <= 1} onClick={() => turn(page - 1)}>{p(part ? "table.newer" : "table.before")}</Button>
        <span className="small soft">{seen.length > 0 && p(part ? "table.place" : "table.placeOf", { from: (page - 1) * PAGE + 1, to: (page - 1) * PAGE + seen.length, of: all.length })}</span>
        <Button variant="outline" focusableWhenDisabled disabled={page >= pages} onClick={() => turn(page + 1)}>{p(part ? "table.older" : "table.next")}</Button>
      </nav>}
    </div>
  );
}
