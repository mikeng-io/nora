import { useLayoutEffect, useRef, type ReactNode } from "react";
import { store } from "../shell/store";

/** What the open page is called, where that is no page of the menu but one thing in it: a connection, a room, a person. */
export const titled = store<string | null>(null);

/** The heading of such a page. A phone has its words in the bar as well, where they stay once the heading is out of sight. */
export function Title({ children }: { children: ReactNode }) {
  const at = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => titled.set(at.current!.textContent));
  useLayoutEffect(() => () => titled.set(null), []);
  return <h1 ref={at}>{children}</h1>;
}
