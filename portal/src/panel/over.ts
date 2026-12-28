import { useNavigate } from "@tanstack/react-router";
import { useView } from "./view";

/** Marks the step of the browser that opened something over the page. */
const OVER = "over";
/** What of a page is open over it on a phone, by its id in the address. Opening it is a step of its own, so the way back closes it and the page is as it was. */
export function useOver(): [string | undefined, (id: string | null) => void] {
  const [{ show: open }] = useView(), go = useNavigate();
  const to = (show: string | undefined, replace: boolean) => void go({ to: ".", search: ((was: object) => ({ ...was, show })) as never, replace, viewTransition: false, ...(show && { state: { [OVER]: true } as never }) });
  return [open, (id) => {
    if (id) to(id, false);
    // One whose address was opened has no step before it that would be this page.
    else if ((history.state as Record<string, unknown> | null)?.[OVER]) history.back();
    else to(undefined, true);
  }];
}
