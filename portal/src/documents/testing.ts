// Documents that hold everything the stored form allows, made from its own definition, so that an
// input added to it is in them without anybody thinking of it. For tests alone.
import type { z } from "zod";
import { COMPONENT_NAMES, components, CONTAINERS, MAX_DEPTH, type DocumentNode } from "./catalog";

type Def = { type: string; checks?: { _zod: { def: { minimum?: number; maximum?: number } } }[]; shape: Record<string, z.ZodType>; innerType: z.ZodType; element: z.ZodType; entries: Record<string, string> };
/** The least and the most of a text's length, a list's length or a number. */
type Bound = { minLength?: number | null; maxLength?: number | null; minValue?: number | null; maxValue?: number | null };
/** How much is made: every optional input or none, and how many of what may be several, up to what is allowed. */
export type How = { optional: boolean; many: number; long?: boolean };

export function maker(how: How) {
  let nth = 0;
  // Every text is another one, so that a word that was lost, or put in place of another, is missed.
  const texts = (n: number) => [
    `w${n}q`, `https://example.com/w${n}q`, `2027-${String(1 + (n % 12)).padStart(2, "0")}-${String(1 + (n % 28)).padStart(2, "0")}`,
    `${String(n % 24).padStart(2, "0")}:${String((n * 7) % 60).padStart(2, "0")}`, `555${n % 10} 0${100 + (n % 900)}`, n.toString(16).padStart(12, "a"), `flowchart LR\n  A[w${n}q]-->|x| B`,
  ];
  const make = (schema: z.ZodType): unknown => {
    const def = schema.def as unknown as Def, own = schema as unknown as Bound, checks = (def.checks ?? []).map((c) => c._zod.def);
    const minimum = own.minLength ?? own.minValue ?? checks.find((c) => c.minimum !== undefined)?.minimum ?? 0;
    const maximum = own.maxLength ?? own.maxValue ?? checks.find((c) => c.maximum !== undefined)?.maximum ?? Infinity;
    const n = ++nth;
    switch (def.type) {
      case "object": return Object.fromEntries(Object.entries(def.shape).flatMap(([key, s]) => (how.optional || !["optional", "default"].includes(s.def.type) ? [[key, make(s)]] : [])));
      case "optional": case "default": return make(def.innerType);
      case "enum": return Object.values(def.entries)[n % Object.keys(def.entries).length];
      case "array": return Array.from({ length: Math.min(maximum, Math.max(minimum, how.many)) }, () => make(def.element));
      case "number": return [n + 0.25, 1 + (n % Math.min(maximum, 1000)), minimum + 0.5].find((v) => schema.safeParse(v).success)!;
      case "string": {
        const fits = texts(n).find((v) => schema.safeParse(v).success)!;
        return how.long && fits === `w${n}q` ? fits.padEnd(maximum, "~") : fits;
      }
      default: throw new Error(`the stored form has a ${def.type} that nothing here makes`);
    }
  };
  const block = (type: DocumentNode["type"], children?: DocumentNode[]): DocumentNode => ({ type, props: make(components[type].props) as DocumentNode["props"], ...(children && { children }) });
  return { block, page: (children: DocumentNode[]) => ({ version: 1, root: block("Page", children) }) };
}

const LEAVES = COMPONENT_NAMES.filter((n) => !CONTAINERS.has(n));
const HOLD = ["Section", "Card", "Grid"] as const;

/** Every block with every input, in every order of three containers, and as deep as a document may go. */
export function everything(how: How) {
  const { block, page } = maker(how);
  const all = () => LEAVES.map((name) => block(name));
  const nested = HOLD.flatMap((a) => HOLD.flatMap((b) => HOLD.map((c) => page([block(a, [block("Badge"), block(b, [block(c, all()), block("Stat")])])]))));
  const deep = HOLD.map((first, i) => {
    let inner = all();
    for (let depth = MAX_DEPTH - 1; depth > 0; depth--) inner = [block(depth === 1 ? first : HOLD[(depth + i) % 3]!, inner), ...(depth > 1 ? [block("KeyValue")] : [])];
    return page(inner);
  });
  return [page(all()), page([]), page(HOLD.map((name) => block(name))), ...nested, ...deep];
}
