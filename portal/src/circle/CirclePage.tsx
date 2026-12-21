import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useState } from "react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { platformName } from "../shell/people";
import type { MapHandle } from "./mapEngine";
import { MAP_PERSON, MapView } from "./Map";

const KEY_OF = Object.fromEntries(Object.entries(MAP_PERSON).map(([k, id]) => [id, k]));

/** Circle opens on the map: where people are now, a past day and what is coming; rooms follow. */
export function CirclePage({ who }: { who?: string }) {
  const [handle, setHandle] = useState<MapHandle | null>(null);
  const onHandle = useCallback((h: MapHandle | null) => setHandle(h), []);
  useEffect(() => {
    const key = who ? KEY_OF[who] : undefined;
    if (handle && key) handle.pick(key);
  }, [handle, who]);
  return (
    <MapView onHandle={onHandle}>
      <div className="in" style={{ paddingTop: 0 }}>
        <Rooms />
      </div>
    </MapView>
  );
}

function Rooms() {
  const rooms = useQuery(q.rooms);
  return (
    <div className="blk">
      <h2>{t("circle.rooms")}</h2>
      <ul className="list">
        {rooms.data?.payload?.items.map((r) => (
          <li key={r.id}>
            <Link className="li" to="/rooms/$id" params={{ id: r.id }}>
              <div>
                <b>{r.name ?? t("room.unnamed")}</b>
                <div className="small soft">{platformName(r.platform)}</div>
              </div>
            </Link>
          </li>
        ))}
        <li>
          <Link className="li" to="/nora">
            <div>
              <b>Nora</b>
              <div className="small soft">{t("circle.noraLine")}</div>
            </div>
          </Link>
        </li>
      </ul>
    </div>
  );
}
