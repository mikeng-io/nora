import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell } from "lucide-react";
import { useEffect, useState } from "react";
import { q } from "../api/queries";
import { t, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { Row } from "../shell/panes";
import { able, address, ring } from "../shell/push";
import { addHere, removeOne } from "../shell/rings";
import { ReadNotice } from "../threads/ReadNotice";
import { Switch } from "@portal/ui/switch";

const CANNOT = { no: "settings.notifyCannot", homeFirst: "settings.notifyHome", refused: "settings.notifyRefused" } as const satisfies Record<string, MessageKey>;
const WHY = { refused: null, left: "settings.notifyLeft", failed: "settings.notifyFailed" } as const satisfies Record<string, MessageKey | null>;

/** Whether this device is told when Nora writes. Where this Nora tells none, there is nothing to choose and nothing is shown. */
export function Notify() {
  const key = useQuery(q.installation).data?.payload?.items[0]?.notification_key;
  return key ? <Here publicKey={key} /> : null;
}

function Here({ publicKey }: { publicKey: string }) {
  const devices = useQuery(q.notified), client = useQueryClient(), { act, busy, failure } = useAct();
  const [rings, setRings] = useState<boolean | null>(null), [asking, setAsking] = useState(false), [why, setWhy] = useState<MessageKey | null>(null);
  const mine = devices.data?.payload?.items.find((d) => d.current), can = able();
  // The browser may have dropped its half by itself, and then nothing rings, whatever Nora has.
  useEffect(() => { void address().then((has) => setRings(!!has)); }, [devices.dataUpdatedAt]);
  const turn = async (on: boolean) => {
    setWhy(null);
    if (on) {
      setAsking(true);
      const got = await ring(publicKey).catch(() => ({ why: "failed" as const }));
      setAsking(false);
      if ("why" in got) return setWhy(WHY[got.why]);
      await act((person) => addHere(person, got.address));
    } else if (mine) await act((person) => removeOne(person, mine));
    await client.invalidateQueries({ queryKey: q.notified.queryKey });
    setRings(!!(await address()));
  };
  return (
    <div>
      <Row mark={<Bell className="i" aria-hidden="true" />} id="notify" name={t("settings.notify")} line={t(can === "yes" ? "settings.notifyNote" : CANNOT[can])}>
        {can === "yes" && devices.data && rings !== null && <Switch nativeButton render={<button type="button" />} aria-labelledby="notify" aria-describedby="notify-line" checked={!!mine && rings} disabled={busy || asking} onCheckedChange={(on) => void turn(on)} />}
      </Row>
      {can === "yes" && <ReadNotice error={devices.error} what={t("read.rings")} />}
      {why && <p className="small danger" role="alert">{t(why)}</p>}
      {failure}
    </div>
  );
}
