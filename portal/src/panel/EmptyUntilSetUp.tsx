import { cn } from "cn";
import { ArrowRight } from "lucide-react";
import type { ReactNode } from "react";
import { buttonVariants } from "@portal/ui/button";
import { PanelLink, panelLink } from "./link";
import { usePages } from "./pages";
import { p } from "./words";

/** What a page says that has nothing yet, and what comes next: while a step of the first set-up is left, that. */
export function EmptyUntilSetUp({ children }: { children: ReactNode }) {
  const { pages } = usePages();
  return <div className="cp-empty"><p>{children}</p>{pages?.includes("set-up") && <PanelLink to={panelLink("set-up")} data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}>{p("overview.toSetUp")}<ArrowRight className="i" aria-hidden="true" /></PanelLink>}</div>;
}
