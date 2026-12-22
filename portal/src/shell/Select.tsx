import { ChevronDown } from "lucide-react";
import type { ComponentProps } from "react";

/** A choice from a list. Where the browser allows it the open list has the page's look too. */
export function Select(props: ComponentProps<"select">) {
  return (
    <span className="sel">
      <select {...props} />
      <ChevronDown className="i" aria-hidden="true" />
    </span>
  );
}
