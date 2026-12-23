// The files that the sample's Nora made and sent: one of each kind the page tells apart.
import type { Schemas } from "../client";
import { ago, ok, page, rooms } from "./common";
import { samplePicture } from "./pictures";

/** One page of paper with a few words on it, written as a PDF is. */
function paper(lines: string[]): string {
  const words = `BT /F1 26 Tf 64 740 Td 34 TL ${lines.map((l) => `(${l}) Tj T*`).join(" ")} ET`;
  const parts = [
    "<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", `<< /Length ${words.length} >>\nstream\n${words}\nendstream`,
  ];
  let text = "%PDF-1.4\n";
  const at = parts.map((p, i) => { const from = text.length; text += `${i + 1} 0 obj\n${p}\nendobj\n`; return from; });
  const table = text.length;
  return `${text}xref\n0 6\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, "0")} 00000 n \n`).join("")}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${table}\n%%EOF`;
}
const as = (type: string, text: string) => `data:${type},${encodeURIComponent(text)}`;

const HELD: Record<string, () => string> = {
  "file-trail": () => as("application/pdf", paper(["The Peak on Sunday", "08:40  Meet at the tram", "10:30  Coffee at the top", "12:00  Down by the east path"])),
  "file-view": () => samplePicture("ridge")!,
  "file-kyoto": () => as("text/csv", "day,plan\n1,Walk the river\n2,Higashiyama before eight\n"),
  "file-photos": () => as("application/zip", "PK"),
};
/** The bytes of a sample file, by the key its read gave. */
export const sampleFile = (key: string): string | null => HELD[key]?.() ?? null;

const items = (): Schemas["ExportItem"][] => [
  { id: "file-trail", title: "peak-trail.pdf", kind: "link", media_type: "application/pdf", size: 182_000, platform: "signal", room: rooms.hikers.name, created_at: ago(20), revised: true },
  { id: "file-view", title: "the-view-from-the-ridge.png", kind: "chat", media_type: "image/png", size: 1_240_000, platform: "signal", room: rooms.hikers.name, created_at: ago(26), revised: false },
  { id: "file-kyoto", title: "kyoto-days.csv", kind: "chat", media_type: "text/csv", size: 4_100, platform: "portal", room: null, created_at: ago(24 * 2), revised: false },
  { id: "file-photos", title: "every-photograph-of-the-flat-before-the-painters-came-and-after-they-left.zip", kind: "link", media_type: "application/zip", size: 21_600_000, platform: "whatsapp", room: rooms.flat.name, created_at: ago(24 * 16), revised: false },
];
export const files = (): Schemas["computer_exports.list"] => ok(page(items(), "created_at desc,id"));
export function fileItem(id: string): Schemas["computer_exports.item"] | null {
  const item = items().find((f) => f.id === id);
  return item ? ok({ ...item, blob: { key: id, hash: "0".repeat(64) } }) : null;
}
