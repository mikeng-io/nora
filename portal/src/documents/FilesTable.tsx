import { useMemo } from "react";
import { t } from "../i18n";
import { DataTable, type Column } from "../panel/DataTable";
import "../panel/set.css";
import "../panel/shared.css";
import "../panel/table.css";
import { useNames } from "../shell/people";
import { clock } from "../time";
import { dotted, KIND, kindOf, size } from "./files";
import type { FileRowData } from "./RoomFiles";

export type FileTableRow = FileRowData & { room?: string | null | undefined };

/** The Files list as a real table on a desktop (name, kind, size, room or from, when) and a list on a phone.
 * Loaded lazily with `/documents?tab=files` alone, so `DataTable` and the panel's words stay out of the first load. */
export default function FilesTable({ rows, whose = false, partial = false }: { rows: FileTableRow[]; /** True when narrowed to one room, showing who sent each file instead of its room. */ whose?: boolean; /** True when Nora serves the list in parts, so client-side sorting and paging stay off. */ partial?: boolean }) {
  const names = useNames();
  const columns = useMemo<Column<FileTableRow>[]>(() => [
    {
      id: "name",
      name: t("files.col.name"),
      names: true,
      by: (r) => r.name ?? t("file.unnamed"),
      cell: (r) => <span className="filename" dir="auto">{r.name ?? t("file.unnamed")}</span>,
    },
    {
      id: "kind",
      name: t("files.col.kind"),
      by: (r) => t(KIND[kindOf(r.type)].name),
      cell: (r) => t(KIND[kindOf(r.type)].name),
    },
    {
      id: "size",
      name: t("files.col.size"),
      number: true,
      by: (r) => r.size,
      cell: (r) => size(r.size),
    },
    whose
      ? {
          id: "from",
          name: t("files.col.from"),
          cell: (r) => (r.by ? t("files.sentBy", { name: names([r.by], true) }) : t("files.madeByNora")),
        }
      : {
          id: "room",
          name: t("files.col.room"),
          by: (r) => r.room || null,
          cell: (r) => r.room || null,
        },
    {
      id: "day",
      name: t("files.col.day"),
      down: true,
      by: (r) => Date.parse(r.when),
      cell: (r) => <time dateTime={r.when}>{clock(r.when)}</time>,
    },
  ], [whose, names]);

  const mark = (r: FileTableRow) => {
    const Icon = KIND[kindOf(r.type)].icon;
    return <Icon className="i" aria-hidden="true" />;
  };
  const short = (r: FileTableRow) => {
    const kind = t(KIND[kindOf(r.type)].name);
    const place = whose ? (r.by ? t("files.sentBy", { name: names([r.by], true) }) : t("files.madeByNora")) : r.room;
    return { says: dotted([kind, place, clock(r.when)]), value: size(r.size) };
  };
  const shared = {
    label: t("files.tab"),
    columns,
    id: (r: FileTableRow) => r.id,
    to: (r: FileTableRow) => `/files/${r.id}`,
    mark,
    short,
  };
  return partial
    ? <DataTable {...shared} part={{ rows, page: 1, onPage: () => {}, more: false }} />
    : <DataTable {...shared} rows={rows} />;
}
