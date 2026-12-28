import { ChevronsUpDown } from "lucide-react";
import type { ReactNode } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@portal/ui/collapsible";
import { t } from "../i18n";
import { useOthers } from "./others";
import { AppName } from "./Places";

/** What this instance is called. Where other agents run beside it the name opens the way to them, each at its own address. Nothing more is told of one, for it has a sign-in of its own. `children` stand right below the name, open or not. */
export function Named({ name, children }: { name: string; children?: ReactNode }) {
  const others = useOthers();
  if (!others.length) return <><b>{name}</b>{children}</>;
  return (
    <Collapsible className="others">
      <CollapsibleTrigger><b>{name}</b><span className="sr"> {t("nav.others")}</span><ChevronsUpDown className="i" aria-hidden="true" /></CollapsibleTrigger>
      {children}
      <CollapsibleContent>
        <p className="small soft">{t("nav.others")}</p>
        {/* Two may have the same name, so its address stands with it. */}
        <ul>{others.map(({ id, name: called, url }) => <li key={id}><a href={url} target="_blank" rel="noopener noreferrer"><span><AppName name={called} /></span><span className="small soft">{new URL(url).host}</span></a></li>)}</ul>
        <p className="small soft">{t("nav.othersNote")}</p>
      </CollapsibleContent>
    </Collapsible>
  );
}
