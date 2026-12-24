import { nowMs } from "../now";
import { onlyHere } from "../shell/onlyHere";
import { store } from "../shell/store";

/** The code that was shown for one of their accounts. Only this page's memory holds it, so that it can be looked at again after a walk through other pages, and it is never written to the device. */
type Shown = { person: string; account: string; platform: string; code: string; until: string; /** The requests that were open already, which this code did not bring. */ beside: string[] };
const shown = store<Shown | null>(null);
onlyHere(() => { const code = shown.get(); return !!code && Date.parse(code.until) > nowMs(); });

export const forgetCode = () => shown.set(null);
/** A code is good for once: one that has brought its account into a request is over. */
export function forgetUsed(open: { id: string; asked: { platform: string; yours: boolean } }[]) {
  const code = shown.get();
  if (code && open.some((l) => l.asked.yours && l.asked.platform === code.platform && !code.beside.includes(l.id))) forgetCode();
}
export const showCode = (code: Shown) => shown.set(code);
/** The live one for this account of this person. */
export function useCode(person: string | null, account: string): Shown | null {
  const code = shown.use();
  return code && code.person === person && code.account === account && Date.parse(code.until) > nowMs() ? code : null;
}
