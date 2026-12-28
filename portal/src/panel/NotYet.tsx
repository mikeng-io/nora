import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowRight } from "lucide-react";
import type { ReactNode } from "react";
import { buttonVariants } from "@portal/ui/button";
import { addressOf, usePages } from "./pages";
import { p } from "./words";

/** What a page says that has nothing yet, and what comes next: while a step of the first set-up is left, that. */
export function NotYet({ children }: { children: ReactNode }) {
  const { pages } = usePages();
  return <div className="cp-empty"><p>{children}</p>{pages?.includes("set-up") && <Link to={addressOf("set-up") as never} data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}>{p("overview.toSetUp")}<ArrowRight className="i" aria-hidden="true" /></Link>}</div>;
}
