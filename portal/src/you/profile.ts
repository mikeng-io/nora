// What Nora believes about somebody, put as a profile: labelled facts, what they like and do, what is going on, and guesses apart.
import type { Schemas } from "../api/client";
import { t } from "../i18n";
import { called } from "../threads/called";
import { spanTime } from "../threads/when";

type Claim = Schemas["ClaimItem"];
/** One belief as a line: the value where a label stands before it, else its name. */
export type Said = { claim: Claim; glance: string; when: string | null; /** What is a part of the same matter. */ parts: Said[] };
export type Kind = "facts" | "habits" | "now" | "guesses" | "past";
/** Beliefs under one label; those without a label stand together. */
export type Part = { kind: Kind; fields: { label: string | null; said: Said[] }[] };

const KINDS: Kind[] = ["facts", "habits", "now", "guesses", "past"];
/** The words Nora states an attribute in that this page has a label for, in the order of a card. One it does not know yet stands under its own title. */
const LABELLED = ["alias", "home", "work", "role", "education", "birthday", "gender", "languages", "location", "status", "date", "constraint", "instruction"] as const;
const labelled = (word: string | null): (typeof LABELLED)[number] | undefined => LABELLED.find((known) => known === word);

function kindOf({ part, state, until }: Claim, now: number): Kind {
  if (state === "retired" || (part !== "guess" && until && Date.parse(until) <= now)) return "past";
  return part === "fact" ? "facts" : part === "trait" ? "habits" : part === "guess" ? "guesses" : "now";
}

/** The label a fact stands under. */
export function labelOf({ attribute, value, title }: Pick<Claim, "attribute" | "value" | "title">) {
  const word = labelled(attribute);
  return !attribute || !value ? null : word ? t(`you.attribute.${word}`) : title;
}

export function profileOf(claims: Claim[], now: number): Part[] {
  const going = new Set(claims.filter((c) => kindOf(c, now) === "now").map((c) => c.id));
  /** The matter it is told inside, while both go on. */
  const inside = (c: Claim) => (c.under && going.has(c.id) && going.has(c.under) ? c.under : null);
  const said = (claim: Claim, label: string | null, over = false): Said => ({
    claim, glance: (label && claim.value) || (called(claim) ?? t("threads.untitled")), when: over ? null : spanTime(claim, now),
    parts: claims.filter((c) => inside(c) === claim.id).map((c) => said(c, null)),
  });
  return KINDS.flatMap((kind) => {
    const held = claims.filter((c) => kindOf(c, now) === kind && !inside(c)), fields = new Map<string | null, Said[]>();
    if (kind === "facts") held.sort((a, b) => place(a) - place(b));
    for (const claim of held) {
      const label = kind === "facts" ? labelOf(claim) : null;
      fields.set(label, [...(fields.get(label) ?? []), said(claim, label, kind === "past")]);
    }
    return held.length ? [{ kind, fields: [...fields].map(([label, said]) => ({ label, said })) }] : [];
  });
}
function place({ attribute, value }: Claim) {
  const word = labelled(attribute);
  return !attribute || !value ? LABELLED.length + 1 : word ? LABELLED.indexOf(word) : LABELLED.length;
}
