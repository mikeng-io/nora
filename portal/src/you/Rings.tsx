import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing } from "lucide-react";
import { Unserved } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { removeOne } from "../shell/rings";
import { ReadNotice } from "../threads/ReadNotice";
import { useActHere } from "./keyboard";
import { Button } from "@portal/ui/button";

/** That the browser of a session is told when Nora writes, and the way to end that. */
export function Rings({ session }: { session: string }) {
  const device = useQuery(q.notified).data?.payload?.items.find((d) => d.session === session), client = useQueryClient();
  const { act, busy, failure } = useActHere();
  if (!device) return null;
  const stop = async () => {
    await act((person) => removeOne(person, device));
    await client.invalidateQueries({ queryKey: q.notified.queryKey });
  };
  return (
    <div className="rings">
      <BellRing className="i" aria-hidden="true" />
      <span className="small" id={`r-${device.id}`}>{t("you.rings", { device: device.label })}</span>
      <Button variant="ghost" size="sm" aria-describedby={`r-${device.id}`} disabled={busy} onClick={() => void stop()}>{t("you.ringsOff")}</Button>
      {failure}
    </div>
  );
}

/** Said once under the devices, where it cannot be told which of them ring. */
export function RingsUnread() {
  const { error } = useQuery(q.notified);
  return error instanceof Unserved ? null : <ReadNotice error={error} what={t("read.rings")} />;
}
