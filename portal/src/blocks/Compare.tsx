import type { CSSProperties, ReactNode } from "react";
import { t } from "../i18n";
import type { Props } from "./blocks";
import { Facts } from "./parts";
import { Photo } from "./shared";

type Shown = Omit<Props<"Compare">["options"][number], "title"> & { title: string; says?: string; act?: ReactNode };

/** Options side by side, their parts level with each other. In a card each may carry its button. */
export const Options = ({ of, label }: { of: Shown[]; label?: string }) => (
  <ul className="bk-compare" aria-label={label} style={{ "--many": of.length } as CSSProperties}>
    {of.map((o, i) => (
      <li key={i} dir="auto" data-best={o.best}>
        {o.picture ? <Photo of={o.picture} /> : <i />}
        <div>
          <p className="bk-top"><b>{o.title}</b>{o.best && <span className="tag cu">{t("block.best")}</span>}</p>
          {o.says && <p className="small soft">{o.says}</p>}
          {o.facts.length > 0 && <Facts props={{ items: o.facts }} />}
        </div>
        {o.act}
      </li>
    ))}
  </ul>
);
