// What a client may do, in words.
import { listed, t, type MessageKey } from "../i18n";

/** One that this page has no words for yet is said to be there, and never by Nora's own name for it. */
const inWords = (kind: string) => (t(`you.may.${kind}` as MessageKey) as string | undefined) ?? t("you.mayOther");
export const mayDo = (kinds: readonly string[]) => kinds.length ? t("you.mayDo", { what: listed([...new Set(kinds.map(inWords))]) }) : t("you.mayLook");
