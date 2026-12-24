// What Nora believes about somebody, put as a profile: labelled facts, what they like and do, what is going on, and guesses apart.
import type { Schemas } from "../api/client";
import { t } from "../i18n";
import { called } from "../threads/called";
import { spanTime } from "../threads/when";

type Claim = Schemas["ClaimItem"];
type Attribute = NonNullable<Claim["attribute"]>;
/** One belief as a line: the value where a label stands before it, else its name. */
export type Said = { claim: Claim; glance: string; when: string | null };
export type Kind = "facts" | "habits" | "now" | "guesses" | "past";
/** Beliefs under one label; those without a label stand together. */
export type Part = { kind: Kind; fields: { label: string | null; said: Said[] }[] };

const KINDS: Kind[] = ["facts", "habits", "now", "guesses", "past"];
/** The order of a card: who somebody is before what they have and ask for. */
const ORDER: Attribute[] = ["home", "work", "education", "birthday", "languages", "relationship", "nickname", "diet", "owns", "request", "other"];

function kindOf({ part, state, until }: Claim, now: number): Kind {
  if (state === "retired" || (part !== "guess" && until && Date.parse(until) <= now)) return "past";
  return part === "fact" ? "facts" : part === "trait" ? "habits" : part === "guess" ? "guesses" : "now";
}

/** The label a fact stands under. One of no kind this page knows is labelled by its own name. */
const labelOf = (claim: Claim) => (!claim.attribute || !claim.value ? null : claim.attribute === "other" ? claim.short_name : t(`you.attribute.${claim.attribute}`));

export function profileOf(claims: Claim[], now: number): Part[] {
  return KINDS.flatMap((kind) => {
    const held = claims.filter((c) => kindOf(c, now) === kind), fields = new Map<string | null, Said[]>();
    if (kind === "facts") held.sort((a, b) => place(a) - place(b));
    for (const claim of held) {
      const label = kind === "facts" ? labelOf(claim) : null;
      const said = { claim, glance: (label && claim.value) || (called(claim) ?? t("threads.untitled")), when: kind === "past" ? null : spanTime(claim, now) };
      fields.set(label, [...(fields.get(label) ?? []), said]);
    }
    return held.length ? [{ kind, fields: [...fields].map(([label, said]) => ({ label, said })) }] : [];
  });
}
const place = ({ attribute, value }: Claim) => (attribute && value ? ORDER.indexOf(attribute) : ORDER.length);
