import { File, FileArchive, FileImage, FileMusic, FilePlay, FileSpreadsheet, FileText, type LucideIcon } from "lucide-react";
import { inLanguage, type MessageKey } from "../i18n";

export type FileKind = "picture" | "sound" | "video" | "pdf" | "table" | "text" | "packed" | "other";
const NAMED: Record<string, FileKind> = {
  "application/pdf": "pdf", "text/csv": "table", "text/plain": "text", "text/markdown": "text",
  "application/zip": "packed", "application/gzip": "packed", "application/x-7z-compressed": "packed",
};
const LED: Record<string, FileKind> = { image: "picture", audio: "sound", video: "video" };
/** What a file is to whoever gets it, by the type Nora read from its bytes. */
export const kindOf = (type: string): FileKind => NAMED[type] ?? LED[type.split("/")[0]!] ?? "other";

/** The pictures a browser may show by themselves. A drawing that may hold a script is not one of them. */
const PICTURES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
/** Whether it opens in a tab of its own. Nora sends every file in a way that lets nothing in it run there, and a player is something that runs. */
export const opensAlone = (type: string) => PICTURES.includes(type);
/** Whether the page shows it. Whatever may hold a script, a PDF too, is only ever given to keep. */
export const isShown = (type: string) => opensAlone(type) || /^(audio|video)\//.test(type);

export const KIND: Record<FileKind, { icon: LucideIcon; name: MessageKey }> = {
  picture: { icon: FileImage, name: "file.picture" }, sound: { icon: FileMusic, name: "file.sound" }, video: { icon: FilePlay, name: "file.video" },
  pdf: { icon: FileText, name: "file.pdf" }, table: { icon: FileSpreadsheet, name: "file.table" }, text: { icon: FileText, name: "file.text" },
  packed: { icon: FileArchive, name: "file.packed" }, other: { icon: File, name: "file.other" },
};

const measured = (unit: "kilobyte" | "megabyte") => inLanguage((l) => new Intl.NumberFormat(l, { style: "unit", unit, maximumFractionDigits: 1 }));
const kilobytes = measured("kilobyte"), megabytes = measured("megabyte");
export const size = (bytes: number) => (bytes < 1_000_000 ? kilobytes().format(bytes / 1000) : megabytes().format(bytes / 1_000_000));

/** Who sent a file when Nora cannot say. */
export const NOBODY = { id: "", name: null };
/** What is known about one, in a row. It takes words alone, so that something else is refused before it is ever shown. */
export const dotted = (all: (string | null | undefined | false)[]) => all.filter(Boolean).join(" · ");
