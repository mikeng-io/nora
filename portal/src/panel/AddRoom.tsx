import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";
import { isHere, type Place } from "../api/managed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { chosen } from "../manage/chosen";
import { nameOf } from "../manage/Board";
import { useOnlyHere } from "../shell/onlyHere";
import { platformName } from "../shell/people";
import { Held } from "../threads/ReadNotice";
import { Head } from "./parts";
import { addressOfPlace, Besides, changes, useRegistry, whyNot } from "./registry";
import { BackToRooms, InRoom } from "./Room";
import { useView } from "./view";
import { p } from "./words";

/** How each platform writes the id of a group, as Nora takes it. */
const D = "\\d{17,20}", IDS: Record<string, RegExp> = { signal: /^[A-Za-z0-9+/]{43}=$/, telegram: /^-\d{5,20}$/, whatsapp: /^\d[\d-]{4,40}@g\.us$/, discord: RegExp(`^${D}/${D}$`), instagram: /^\d{5,30}$/ }, SERVER = RegExp(`^${D}$`);
type Platform = "signal" | "telegram" | "whatsapp" | "discord" | "instagram";

/** Adds a room or a group. `on`: the platforms that she has an account on, as far as that is told. */
export function AddPage({ what, on }: { what: "new" | "new-group"; on: string[] | null }) {
  const read = useQuery(q.places), places = read.data?.payload?.items ?? [], top = places.find((x) => x.kind === "instance"), units = places.filter((x) => x.kind === "unit" && isHere(x) && changes(x)), group = what === "new-group", can = group ? changes(top) : units.length > 0, why = group ? top : places.find((x) => x.kind === "unit");
  return (
    <>
      <BackToRooms />
      <Head title={p(group ? "rooms.new.groupTitle" : "rooms.new.title")} lede={group ? p("rooms.new.groupNote") : undefined} />
      <Held read={read} what={t("read.managed")} many={3}>{() => (can ? group ? <AddGroup first={!places.some((x) => x.kind === "unit")} /> : <Room units={units} mayAll={changes(top)} on={on} /> : <p className="soft">{why ? whyNot(why) : p("rooms.unknown")}</p>)}</Held>
    </>
  );
}

const Row = ({ id, name, note, wrong, children }: { id: string; name: string; note?: string | undefined; wrong?: string | null; children: ReactNode }) => (
  <div className="cp-asks"><label htmlFor={id} id={`${id}-name`}>{name}</label>{children}{wrong ? <p id={`${id}-note`} role="alert" className="small danger">{wrong}</p> : note && <p id={`${id}-note`} className="small soft">{note}</p>}</div>
);

/** Names a group and adds it. `onMade`: what follows, in place of the page of the new one. */
export function AddGroup({ first, onMade }: { first: boolean; onMade?: () => void }) {
  const [name, setName] = useState(""), [wrong, setWrong] = useState<string | null>(null), { ask, busy, says } = useRegistry(), go = useNavigate(), id = useId();
  useOnlyHere(!!name);
  const add = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return setWrong(p("rooms.new.noName"));
    const came = await ask({ kind: "add_unit", name: name.trim() });
    if (!came?.payload?.subject || came.reason) return;
    if (onMade) onMade();
    else void go({ to: addressOfPlace(came.payload.subject) as never });
  };
  return (
    <form className="cp-give" onSubmit={(e) => void add(e)}>
      <Row id={id} name={p("rooms.set.unitName")} note={p("rooms.set.unitNameNote")} wrong={wrong}><Input id={id} autoComplete="off" maxLength={100} aria-describedby={`${id}-note`} aria-invalid={!!wrong || undefined} value={name} onChange={(e) => { setName(e.target.value); setWrong(null); }} /></Row>
      {first && <p className="note"><span>{p("rooms.new.first")}</span></p>}
      {says}
      <div><Button type="submit" disabled={busy}>{p("rooms.addGroup")}</Button></div>
    </form>
  );
}

function Room({ units, mayAll, on }: { units: Place[]; mayAll: boolean; on: string[] | null }) {
  const [{ group }] = useView(), last = chosen.get(), [to, setTo] = useState(() => (units.find((u) => u.id === group) ?? units.find((u) => u.id === last?.id) ?? units[0]!).id), unit = units.find((u) => u.id === to) ?? units[0]!;
  const platforms = (Object.keys(IDS) as Platform[]).filter((x) => !on?.length || on.includes(x)), [platform, setPlatform] = useState(platforms[0]!), [server, setServer] = useState(false), [native, setNative] = useState(""), [name, setName] = useState(""), [wrong, setWrong] = useState<string | null>(null);
  const registry = useRegistry(), { ask, busy, says, mean, forget } = registry, go = useNavigate(), id = useId(), whole = platform === "discord" && mayAll && server;
  useOnlyHere(!!native || !!name);
  const came = (is: Awaited<ReturnType<typeof ask>>) => { if (is?.payload?.subject && !is.reason) void go({ to: addressOfPlace(is.payload.subject) as never }); };
  const add = async (e: FormEvent) => {
    e.preventDefault();
    if (!(whole ? SERVER : IDS[platform]!).test(native.trim())) { document.getElementById(`${id}-id`)?.focus(); return setWrong(p("rooms.new.wrongId", { platform: platformName(platform) })); }
    came(await ask({ kind: whole ? "add_space" : "add_room", platform, native_id: native.trim(), unit: unit.id, ...(name.trim() && { name: name.trim() }) }));
  };
  const anew = () => { setWrong(null); forget(); };
  return (
    <div className="cp-new">
      {units.length > 1 && <Row id={`${id}-unit`} name={p("rooms.new.unit")}><Select items={units.map((u) => ({ value: u.id, label: nameOf(u) }))} value={unit.id} onValueChange={(v) => { if (v) { setTo(v); anew(); } }}><SelectTrigger id={`${id}-unit`} aria-labelledby={`${id}-unit-name`}><SelectValue /></SelectTrigger><SelectContent>{units.map((u) => <SelectItem key={u.id} value={u.id}>{nameOf(u)}</SelectItem>)}</SelectContent></Select></Row>}
      {unit.words_inside && <section className="cp-give"><h2>{p("rooms.new.inside")}</h2><p>{p("rooms.new.insideNote")}</p><InRoom unit={unit} /></section>}
      <form className="cp-give" onSubmit={(e) => void add(e)}>
        <h2>{p(unit.words_inside ? "rooms.new.byId" : "rooms.new.byIdAlone")}</h2>
        <p>{p("rooms.new.byIdNote")}</p>
        <Row id={`${id}-on`} name={p("rooms.new.platform")}><Select items={platforms.map((x) => ({ value: x, label: platformName(x) }))} value={platform} onValueChange={(v) => { if (v) { setPlatform(v); anew(); } }}><SelectTrigger id={`${id}-on`} aria-labelledby={`${id}-on-name`}><SelectValue /></SelectTrigger><SelectContent>{platforms.map((x) => <SelectItem key={x} value={x}>{platformName(x)}</SelectItem>)}</SelectContent></Select></Row>
        {platform === "discord" && mayAll && <Row id={`${id}-what`} name={p("rooms.new.what")}><ToggleGroup aria-labelledby={`${id}-what-name`} value={[whole ? "space" : "room"]} onValueChange={([v]) => { if (v) { setServer(v === "space"); anew(); } }}><ToggleGroupItem value="room">{p("rooms.new.what.room")}</ToggleGroupItem><ToggleGroupItem value="space">{p("rooms.new.what.space")}</ToggleGroupItem></ToggleGroup></Row>}
        <Row id={`${id}-id`} name={p("rooms.new.id")} note={p(whole ? "rooms.new.id.server" : `rooms.new.id.${platform}`)} wrong={wrong}><Input id={`${id}-id`} className="cp-native" autoComplete="off" autoCapitalize="off" spellCheck={false} maxLength={128} aria-describedby={`${id}-id-note`} aria-invalid={!!wrong || undefined} value={native} onChange={(e) => { setNative(e.target.value); anew(); }} /></Row>
        <Row id={`${id}-name`} name={p("rooms.set.name")} note={p("rooms.set.nameNote", { platform: platformName(platform) })}><Input id={`${id}-name`} autoComplete="off" maxLength={100} aria-describedby={`${id}-name-note`} value={name} onChange={(e) => { setName(e.target.value); forget(); }} /></Row>
        {says}
        <div><Button type="submit" disabled={busy || !native.trim()}>{p("rooms.new.go")}</Button></div>
      </form>
      <Besides of={registry} title={p("rooms.sure.add", { unit: nameOf(unit) })} go={p("rooms.new.go")} unit={unit} onGo={() => void mean().then(came)} />
    </div>
  );
}
