import type { ReactNode } from "react";

/** For tests: the set's window where it is asked for and at once, not at the end of the page. What the window itself does is the set's. */
export const Dialog = ({ open, children }: { open: boolean; children: ReactNode }) => open && children;
export const DialogContent = ({ children }: { children: ReactNode }) => <div role="dialog">{children}</div>;
export const DialogTitle = ({ children }: { children: ReactNode }) => <h2>{children}</h2>;
export const DialogClose = () => null;
