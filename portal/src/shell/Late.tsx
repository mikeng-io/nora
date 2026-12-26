import { CatchBoundary } from "@tanstack/react-router";
import { Suspense, type ReactNode } from "react";
import { Broken } from "./Lost";

/** A part of a page whose code comes by itself. Where that does not arrive the rest of the page stays, and `without` stands in its place. */
export const Late = ({ children, meanwhile, without = Broken }: { children: ReactNode; meanwhile?: ReactNode; without?: () => ReactNode }) => (
  <CatchBoundary getResetKey={() => ""} errorComponent={without}><Suspense fallback={meanwhile}>{children}</Suspense></CatchBoundary>
);
