import type { Health as Part } from "../api/proposed";
import { t } from "../i18n";
import { age } from "../time";

const SAID = { working: "manage.working", down: "manage.down", unknown: "manage.unknown" } as const;

/** Whether each of Nora's parts works. */
export function Health({ parts }: { parts: Part[] }) {
  return (
    <ul className="vitals">
      {parts.map((h) => (
        <li key={h.part} data-state={h.state}>
          <i aria-hidden="true" />
          <div><b>{h.part}</b><span className="small soft">{h.detail}</span></div>
          <span className="small">{h.since && h.state !== "working" ? `${t(SAID[h.state])}, ${age(h.since)}` : t(SAID[h.state])}</span>
        </li>
      ))}
    </ul>
  );
}
