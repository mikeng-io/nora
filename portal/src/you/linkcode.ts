import { nowMs } from "../now";
import { store } from "../shell/store";

/** The code that was shown for one of their accounts. Only this page's memory holds it, so that it can be looked at again after a walk through other pages, and it is never written to the device. */
type Shown = { person: string; account: string; code: string; until: string };
const shown = store<Shown | null>(null);

export const forgetCode = () => shown.set(null);
export const showCode = (code: Shown) => shown.set(code);
/** The live one for this account of this person. */
export function useCode(person: string | null, account: string): Shown | null {
  const code = shown.use();
  return code && code.person === person && code.account === account && Date.parse(code.until) > nowMs() ? code : null;
}
