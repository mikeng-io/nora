import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { Avatar, platformName } from "../shell/people";
import { age } from "../time";
import { ReadNotice } from "../threads/ReadNotice";

export function PersonPage({ id }: { id: string }) {
  const identities = useQuery(q.identities);
  const positions = useQuery(q.positions);
  const rooms = useQuery(q.rooms);
  const me = useQuery(q.me).data?.payload?.person.id;
  const person = identities.data?.payload?.items.find((p) => p.id === id);
  const position = positions.data?.payload?.items.find((p) => p.person_id === id);
  const name = id === me ? t("people.you") : person?.display_name;
  const allRooms = rooms.data?.payload?.items ?? [];
  const members = useQueries({ queries: allRooms.map((r) => q.roomPeople(r.id)) });
  const shared = allRooms.filter((_, i) => members[i]?.data?.payload?.some((p) => p.id === id));
  return (
    <div className="in">
      <Link to="/circle" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("nav.circle")}
      </Link>
      <ReadNotice error={identities.error} what={t("read.people")} />
      {identities.data && !person && <p className="soft">{t("person.notThere")}</p>}
      {person && name && (
        <>
          <div className="top" style={{ alignItems: "center" }}>
            <Avatar person={{ id, name: person.display_name }} large />
            <div>
              <h1>{name}</h1>
              <p className="soft">
                {position?.sharing === "sharing" && position.position
                  ? t("person.sharing", { age: age(position.position.taken_at) })
                  : position?.sharing === "unavailable"
                    ? t("person.cantCheck")
                    : t("circle.notSharing")}
              </p>
            </div>
          </div>
          <div className="quickopts">
            {position?.sharing === "sharing" && (
              <Link className="b" to="/circle" search={{ who: id }} viewTransition>
                <MapPin className="i" aria-hidden="true" />
                {t("person.theirDay")}
              </Link>
            )}
            <button className="b" onClick={() => askAbout({ kind: "person", id, label: person.display_name })}>
              <MessageCircle className="i" aria-hidden="true" />
              {t("person.ask")}
            </button>
          </div>
          <div className="blk">
            <h2>{t("person.rooms")}</h2>
            <ul className="list">
              {shared.map((r) => (
                <li key={r.id}>
                  <Link className="li" to="/rooms/$id" params={{ id: r.id }}>
                    <div>
                      <b>{r.name ?? t("room.unnamed")}</b>
                      <div className="small soft">{platformName(r.platform)}</div>
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </>
      )}
    </div>
  );
}
