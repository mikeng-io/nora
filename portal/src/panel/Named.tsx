import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, ChevronsUpDown } from "lucide-react";
import type { ReactNode } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@portal/ui/collapsible";
import { panel } from "../api/panel";
import { secure } from "../shell/secure";
import { p } from "./words";

/** What this instance is called. Where other agents run beside it the name opens the way to them, each at its own address. Nothing more is told of one, for it has a sign-in of its own. `may`: whether they manage anything of the whole of this one. `children` stand right below the name, open or not. */
export function Named({ name, may, children }: { name: string; may: boolean; children?: ReactNode }) {
  const read = useQuery({ ...panel.instances, enabled: may }), others = may ? (read.data?.payload?.items ?? []).filter((x) => secure(x.url)) : [];
  if (!others.length) return <><b>{name}</b>{children}</>;
  return (
    <Collapsible className="cp-others">
      <CollapsibleTrigger><b>{name}</b><span className="sr"> {p("others")}</span><ChevronsUpDown className="i" aria-hidden="true" /></CollapsibleTrigger>
      {children}
      <CollapsibleContent>
        <p className="small soft">{p("others")}</p>
        {/* Two may have the same name, so its address stands with it. */}
        <ul>{others.map(({ id, name: called, url }) => <li key={id}><a href={url} rel="noreferrer"><span><b>{called}</b><span className="small soft">{new URL(url).host}</span></span><ArrowUpRight className="i" aria-hidden="true" /></a></li>)}</ul>
        <p className="small soft">{p("others.note")}</p>
      </CollapsibleContent>
    </Collapsible>
  );
}
