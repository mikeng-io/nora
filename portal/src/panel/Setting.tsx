import { Link } from "@tanstack/react-router";
import { ArrowRight, Check } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Combobox, ComboboxContent, ComboboxEmpty, ComboboxInput, ComboboxItem, ComboboxList, ComboboxTrigger } from "@portal/ui/combobox";
import { Input } from "@portal/ui/input";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@portal/ui/input-group";
import { RadioGroup, RadioGroupItem } from "@portal/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import { Switch } from "@portal/ui/switch";
import type { Declared, Setting, Value } from "../api/panel";
import { inLanguage, language, listed } from "../i18n";
import { useOnlyHere } from "../shell/onlyHere";
import { nameOf } from "../shell/people";
import { clock } from "../time";
import { settle } from "../you/keyboard";
import { Below } from "./Below";
import type { KeyOf } from "./Behaviour";
import { useChange } from "./change";
import type { KeyAt } from "./Connections";
import { Line } from "./Line";
import { useOver } from "./over";
import { counted } from "./parts";
import { p } from "./words";

/** A declaration's words, and whether its number counts seconds. */
type Words = Declared & { seconds?: boolean };
/** A setting whose release has no words in this language is called by its own name. */
export const declared = ({ id, words }: Setting): Words => ({ ...(words[language.get()] ?? { name: id, about: "", choices: {}, unit: null }), seconds: words.en?.unit === "seconds" });
const SPANS = [["day", 86_400], ["hour", 3_600], ["minute", 60], ["second", 1]] as const;
const spanFormat = inLanguage((l) => Object.fromEntries(SPANS.map(([unit]) => [unit, new Intl.NumberFormat(l, { style: "unit", unit, unitDisplay: "long" })])) as Record<(typeof SPANS)[number][0], Intl.NumberFormat>);
/** A length of time that is counted in seconds, in the largest unit that says all of it: 1200 is "20 minutes" and 90 "90 seconds". */
export function spanned(seconds: number): string {
  const [unit, size] = SPANS.find(([, size]) => seconds >= size && seconds % size === 0) ?? SPANS[3];
  return spanFormat()[unit].format(seconds / size);
}
/** A value as its declaration calls it. */
export function valued(value: Value, { choices, unit, seconds }: Words): string {
  if (typeof value === "boolean") return p(value ? "set.on" : "set.off");
  if (typeof value === "number") return seconds ? spanned(value) : unit ? `${counted(value)} ${unit}` : counted(value);
  return value ? (choices[value] ?? value) : p("set.unset");
}
/** Where the page of one setting is. */
export const addressOfSetting = ({ id, slug }: Pick<Setting, "id" | "slug">) => `/panel/behaviour/${slug ?? id}`;
/** Without these she answers nobody. They count at once only while she runs without a model, and then she starts anew for them. */
const OF_MODEL = ["llm.provider", "llm.model"];
/** What is stored, and null while nothing is: what an operation names as seen. It may be one that does not hold. */
const set = ({ value, standard, ignored }: Setting) => ignored ?? (standard ? null : value);

/** Whether a value costs, reaches or keeps more than the one that holds: for certain, or maybe, where only its name is known. */
export function isMore({ more, choices, value: now }: Pick<Setting, "more" | "choices" | "value">, to: Value): "will" | "may" | null {
  if (!more || to === now || now === null) return null;
  if (typeof to === "boolean") return to ? "will" : null;
  if (typeof to === "number") return to > Number(now) ? "will" : null;
  const [at, was] = [choices?.indexOf(to) ?? -1, choices?.indexOf(String(now)) ?? -1];
  return at < 0 || was < 0 ? "may" : at > was ? "will" : null;
}

/** What is wrong with what was typed, before anybody is asked: only what the declaration says itself. */
function wrong({ kind, least, most, whole, default: standard }: Setting, to: Value, typed: string): string | null {
  // Where there is a default she can do without one.
  if (kind === "text") return String(to).trim() || standard !== null ? null : p("set.empty");
  if (kind === "flag") return null;
  if (!typed.trim() || !Number.isFinite(to)) return p("set.number");
  if (whole && !Number.isInteger(to)) return p("set.whole");
  return (least !== null && Number(to) < least) || (most !== null && Number(to) > most) ? bounds({ least, most }) : null;
}
const bounds = ({ least, most }: Pick<Setting, "least" | "most">) => (least !== null && most !== null ? p("set.bounds", { least: counted(least), most: counted(most) }) : least !== null ? p("set.atLeast", { least: counted(least) }) : most !== null ? p("set.atMost", { most: counted(most) }) : null);

/** What somebody means to set and has not yet. `typed` is how it stands in the field, `seen` what was set when they began, and `back` that the default is to hold again. */
type Meant = { to: Value; typed: string; seen: Value | null; back?: boolean };

/** One setting as its declaration draws it: what it does, its value with where that comes from, and the control that its kind asks for. Nothing counts before it was said what follows, and saved. */
export function SettingRow({ setting, all, out = false, sought, keyAt, keyOf, phone = false }: { setting: Setting; all: Setting[]; /** Whether something else is looked for. */ out?: boolean; /** Whether its own address was opened. */ sought: boolean; /** Where a key is given that Nora says she lacks. */ keyAt: (id: string | null) => KeyAt; /** Of one whose value is a provider: whether she has a key for it. */ keyOf?: (name: string) => KeyOf | undefined; /** Whether it is a row that opens over the page, where it is changed. */ phone?: boolean }) {
  const words = declared(setting), { readers, id, value, standard, runs, ignored, changed_at: at, changed_by: by, at_host: atHost, applies, more } = setting, now = set(setting), uid = useId(), row = useRef<HTMLLIElement>(null);
  const [meant, setMeant] = useState<Meant | null>(null), [saved, setSaved] = useState(false);
  const called = (names: string[] = []) => listed(names.map((name) => { const one = all.find((s) => s.id === name); return one ? declared(one).name : name; }));
  const { ask, busy, noted, says, forget } = useChange(({ reason, names, rule }) => {
    // What it is now stands beside the question, and the way on with it.
    if (reason === "stale_revision") return null;
    if (reason === "clash") return <>{p("set.clash")} {rule?.[language.get()]}</>;
    if (reason === "in_file") return p("set.inFile", { names: called(names) });
    if (reason === "no_credential") {
      // Of a provider it is known whose key that is, for its name is what was chosen.
      const of = id.endsWith(".provider") && meant && !meant.back ? String(meant.to) : null;
      const at = keyAt(of && id === "llm.provider" ? `models.${of}` : of);
      return <>{of ? p("set.noKey", { name: valued(of, words) }) : p("set.noKeys")} {at === "host" ? p("set.keyAtHost") : at === "others" ? p("set.keyByOthers") : at && <Link className="cp-go" to={at.to as never}>{p(of ? "set.toKey" : "set.toKeys")}<ArrowRight className="i" aria-hidden="true" /></Link>}</>;
    }
    return undefined;
  }, true);
  useOnlyHere(!!meant);
  // What the question was answered with is gone by then, so the keyboard goes back to what it was about.
  const asked = useRef(false);
  useEffect(() => { if (asked.current && !meant && !phone) settle(row.current?.querySelector<HTMLElement>("[role=switch], [role=combobox], input")); asked.current = !!meant; }, [meant]);
  // On a low screen what is asked begins below the edge of what is open, so it is brought into sight with what answers it.
  const question = useRef<HTMLDivElement>(null), sheet = useOver({ only: id, first: phone && sought ? id : undefined, held: busy, drop: () => { if (meant) { forget(); setMeant(null); } } }), opened = !!sheet.open, asking = !!meant;
  useEffect(() => { if (opened && asking) question.current?.lastElementChild?.scrollIntoView?.({ block: "nearest" }); }, [opened, asking]);
  useEffect(() => { if (sought) row.current?.scrollIntoView?.({ block: "center" }); }, [sought]);
  const means = (to: Value, typed = String(to)) => {
    forget();
    setSaved(false);
    setMeant(to === value && typed === String(to) && !ignored ? null : { to, typed, seen: meant && !meant.back ? meant.seen : now });
  };
  const leave = () => { if (phone) return sheet.close(); forget(); setMeant(null); };
  const fault = meant && !meant.back ? wrong(setting, meant.to, meant.typed) : null, meanwhile = !!meant && meant.seen !== now;
  // Somebody else did just that, or an answer that never came was a yes: there is nothing left to save.
  if (meanwhile && !busy && now === (meant.back ? null : meant.to)) setMeant(null);
  const back = () => { forget(); setSaved(false); setMeant({ to: setting.default!, typed: String(setting.default), seen: now, back: true }); }, goesBack = !atHost && !meant && setting.default !== null;
  const save = async () => {
    if (!meant || fault || busy) return;
    const came = await ask(meant.back ? { kind: "unset_setting", subject: id, seen: now as Value } : { kind: "set_setting", subject: id, value: typeof meant.to === "string" ? meant.to.trim() : meant.to, seen: now });
    if (came?.outcome === "complete") { setMeant(null); setSaved(true); if (phone) sheet.done(); }
  };
  const note = typeof setting.least === "number" || typeof setting.most === "number" ? bounds(setting) : null, less = meant ? isMore(setting, meant.to) : null, /* What isn't taken holds nowhere, so taking it away changes nothing of how she is. */ drops = !!meant?.back && ignored !== null, key = meant && meant.to !== value && meant.to ? keyOf?.(String(meant.to)) : undefined;
  const holds = value === null ? p("set.none") : valued(value, words), drawn = { setting, words, value: meant?.to ?? value, ...(keyOf && { keyOf }), typed: meant?.typed ?? (value === null ? "" : String(value)), labelled: uid, described: `${uid}-does${fault ? ` ${uid}-fault` : ""}`, invalid: !!fault, held: busy, onMean: means };
  const whose = atHost ? p("set.host") : standard || ignored !== null || !at ? (value === null ? p("set.none") : p("set.default")) : by ? p("set.by", { when: clock(at), name: nameOf(by) }) : p("set.at", { when: clock(at) });
  const isSaved = saved && !meant && <span className="st sent"><Check aria-hidden="true" />{p("do.saved")}</span>, untaken = ignored !== null && p("set.ignored", { value: valued(ignored, words), holds: value === null ? p("set.nothing") : valued(value, words) }), waits = runs !== null && value !== null && !meant && p("set.runs", { now: valued(runs, words), next: valued(value, words) });
  const lasting = words.seconds && typeof drawn.value === "number" && drawn.value >= 60 && <span className="small">{spanned(drawn.value)}</span>;
  const form = { onSubmit: (e: FormEvent) => { e.preventDefault(); void save(); }, onKeyDown: (e: KeyboardEvent) => { if (e.key === "Escape" && meant && (e.target as Element).getAttribute("aria-expanded") !== "true") leave(); } };
  const asks = meant && (
    <div className="cp-ask swap" ref={question}>
      {fault ? <p id={`${uid}-fault`} role="alert" className="danger">{fault}{note && fault !== note ? ` ${note}.` : ""}</p> : (
        <p role="status">
          {meanwhile && <b>{now === null ? p("set.meanwhileBack") : p("set.meanwhile", { now: valued(now, words) })} </b>}
          {drops ? p("set.willDrop", { value: valued(ignored, words), holds: valued(meant.to, words) }) : meant.back ? p("set.willBack", { from: valued(now ?? meant.to, words), to: valued(meant.to, words) }) : value === null || value === "" ? p("set.willFirst", { to: valued(meant.to, words) }) : p("set.will", { from: valued(value, words), to: valued(meant.to, words) })}
          {less && more && <> <b>{p(`set.${less === "will" ? "more" : "may"}.${more}`)}</b></>}
          {!drops && <> <span className="soft">{p(readers.length ? "set.everyStart" : applies === "at_once" ? (OF_MODEL.includes(id) ? "set.first" : "set.now") : "set.later")}</span></>}
        </p>
      )}
      {key && !says && meant && <p className={key.how === "untold" ? "small soft" : "small danger"}>{p(key.how === "none" ? "set.hasNoKey" : key.how === "paused" ? "set.keyPaused" : "set.keyUntold", { name: valued(meant.to, words) })}{key.at === "host" ? ` ${p("set.keyAtHost")}` : key.at && key.at !== "others" && <> <Link className="cp-go" to={key.at.to as never}>{p(key.how === "none" ? "set.toKey" : "set.toPaused")}<ArrowRight className="i" aria-hidden="true" /></Link></>}</p>}
      {says}
      {/* What is on its way can't be taken back here. */}
      {!noted && <div>
        <Button type="submit" size="sm" disabled={busy || !!fault}>{p(meanwhile ? "set.allTheSame" : "do.save")}</Button>
        <Button type="button" variant="ghost" size="sm" disabled={phone && busy} onClick={leave}>{p("do.leave")}</Button>
      </div>}
    </div>
  );
  if (phone) return (
    <li ref={row} hidden={out} data-setting={id}>
      <Line name={words.name} value={(atHost || setting.kind !== "flag") && holds} onOpen={() => sheet.to(id)} says={<><span role="status">{isSaved}</span>{!isSaved && (untaken || (waits && p("set.runsNow", { now: valued(runs!, words) })))}</>}>
        {/* What was chosen here is asked about where it can be read, and counts no sooner. The row says what holds, never what is meant. */}
        {!atHost && setting.kind === "flag" && <Switch nativeButton render={<button type="button" />} aria-label={words.name} readOnly={busy} checked={value === true} onCheckedChange={(to) => { means(to); sheet.to(id); }} />}
      </Line>
      <Below id={id} title={<span id={uid}>{words.name}</span>} sheet={sheet}>
        <form className="cp-change-it" {...form}>
          <p className="soft" id={`${uid}-does`}>{words.about}</p>
          {atHost ? <p><strong>{holds}</strong></p> : <><Control {...drawn} listed />{lasting}</>}
          {asks || <>
            {untaken && <p className="small cp-later">{untaken}</p>}
            {waits && <p className="small cp-later">{waits} {p("set.waitsNote")}</p>}
            <div className="cp-set-by"><span className="small soft">{whose}</span>{goesBack && (!standard || ignored !== null) && <Button type="button" variant="ghost" size="sm" onClick={back}>{ignored === null ? p("set.backTo", { to: valued(setting.default!, words) }) : p("set.drop")}</Button>}</div>
          </>}
        </form>
      </Below>
    </li>
  );
  return (
    <li ref={row} hidden={out} data-setting={id} data-sought={sought || undefined} data-meant={!!meant || undefined}>
      <form {...form}>
        <div className="cp-does"><b id={uid}>{words.name}</b><span className="small soft" id={`${uid}-does`}>{words.about}</span></div>
        <div className="cp-holds">
          {atHost ? <strong>{holds}</strong> : <><Control {...drawn} />{lasting}</>}
          <span className="small soft">{whose}</span>
          {goesBack && !standard && ignored === null && <Button type="button" variant="link" size="xs" onClick={back}>{p("set.backTo", { to: valued(setting.default!, words) })}<span className="sr">{`: ${words.name}`}</span></Button>}
          <span role="status" className="small">{isSaved}</span>
        </div>
        {untaken && <p className="small cp-later">{untaken}{goesBack && <> <Button type="button" variant="link" size="xs" onClick={back}>{p("set.drop")}<span className="sr">{`: ${words.name}`}</span></Button></>}</p>}
        {waits && <p className="small cp-later">{waits}</p>}
        {asks}
      </form>
    </li>
  );
}

/** With more choices than this they are looked for by typing. */
const MANY = 8;
type Drawn = { setting: Setting; words: Declared; value: Value | null; typed: string; labelled: string; described: string; invalid: boolean; /** Whether what was chosen is on its way, and nothing else can be meant until it has ended. */ held: boolean; /** Whether there is room to have all that can be chosen in sight, one below the other. */ listed?: boolean; keyOf?: (name: string) => KeyOf | undefined; onMean: (to: Value, typed?: string) => void };
/** What a value is chosen or typed with, by nothing but the declaration. */
function Control({ setting: { kind, choices, whole, most }, words, value, typed, labelled, described, invalid, held, keyOf, listed: all = false, onMean }: Drawn): ReactNode {
  const says = { "aria-labelledby": labelled, "aria-describedby": described, "aria-invalid": invalid || undefined };
  if (kind === "flag" && all) return <label className="cp-way-of cp-turn"><span>{p(value === true ? "set.on" : "set.off")}</span><Switch nativeButton render={<button type="button" />} {...says} readOnly={held} checked={value === true} onCheckedChange={(on) => onMean(on)} /></label>;
  if (kind === "flag") return <Switch nativeButton render={<button type="button" />} {...says} readOnly={held} checked={value === true} onCheckedChange={(on) => onMean(on)} />;
  if (kind === "number") {
    const field = { ...says, readOnly: held, inputMode: whole ? "numeric" as const : "decimal" as const, autoComplete: "off", value: typed, size: Math.max(2, typed.length, String(most ?? "").length) + 1, onChange: (e: { target: { value: string } }) => onMean(e.target.value.trim() ? Number(e.target.value.replace(",", ".")) : NaN, e.target.value) };
    return <InputGroup className="cp-count"><InputGroupInput {...field} />{words.unit && <InputGroupAddon align="inline-end">{words.unit}</InputGroupAddon>}</InputGroup>;
  }
  if (!choices) return <Input className="cp-text" {...says} readOnly={held} autoComplete="off" spellCheck={false} placeholder={p("set.unset")} value={typed} onChange={(e) => onMean(e.target.value, e.target.value)} />;
  const items = choices.map((c) => ({ value: c, label: words.choices[c] ?? c }));
  // What is set and is no choice any more is shown all the same.
  if (typeof value === "string" && value && !choices.includes(value)) items.unshift({ value, label: value });
  if (choices.length <= MANY && all) return (
    <RadioGroup {...says} className="cp-any" readOnly={held} value={(value as string | null) ?? ""} onValueChange={(to) => onMean(String(to))}>
      {items.map((i) => <label key={i.value} className="cp-way-of"><RadioGroupItem value={i.value} /><span>{i.label}{keyOf?.(i.value)?.how === "none" && <span className="small soft">{p("set.withoutKey")}</span>}</span></label>)}
    </RadioGroup>
  );
  if (choices.length <= MANY) return (
    <Select items={items} readOnly={held} value={value as string | null} onValueChange={(to) => { if (to !== null) onMean(to); }}>
      <SelectTrigger {...says}><SelectValue placeholder={p("set.choose")} /></SelectTrigger>
      <SelectContent>{items.map((i) => <SelectItem key={i.value} value={i.value}>{i.label}{keyOf?.(i.value)?.how === "none" && <span className="small soft"> {p("set.withoutKey")}</span>}</SelectItem>)}</SelectContent>
    </Select>
  );
  return <Sought items={items} value={value as string | null} says={says} held={held} onChoose={(to) => onMean(to)} />;
}

type Item = { value: string; label: string };
/** A long list, looked through by typing. */
function Sought({ items, value, says, held, onChoose }: { items: Item[]; value: string | null; says: object; held: boolean; onChoose: (to: string) => void }) {
  const [typed, setTyped] = useState(""), [out, setOut] = useState(false), words = typed.trim();
  // One with a part that begins so stands before one that only has it somewhere: "tok" is Tokyo before it is Vostok.
  const begins = (i: Item) => i.label.toLowerCase().split(/[\s/_-]/).some((part) => part.startsWith(words.toLowerCase())), some = words ? [...items.filter(begins), ...items.filter((i) => !begins(i))] : items;
  const at = items.find((i) => i.value === value) ?? null;
  return (
    <Combobox items={some} readOnly={held} value={at} open={out} onOpenChange={(to: boolean) => setOut(to)} isItemEqualToValue={(a: Item, b: Item) => a.value === b.value} onInputValueChange={(to: string, { reason }: { reason: string }) => setTyped(reason === "input-change" ? to : "")} onValueChange={(to: Item | null) => { if (to) onChoose(to.value); }}
      filter={(item: Item, query: string) => item.value === query.trim() || `${item.label} ${item.value}`.toLowerCase().includes(query.trim().toLowerCase())} limit={60}>
      <ComboboxInput className="cp-seek" placeholder={p("set.finding")} {...says} showTrigger={false}
        // By itself it would empty the field, and what is set would seem to be gone.
        onKeyDown={(e) => { if (e.key === "Escape" && !out) e.preventBaseUIHandler(); }} >
        {/* The arrows open it from the field as well, so this is for a finger alone. */}
        <InputGroupAddon align="inline-end"><InputGroupButton size="icon-sm" variant="ghost" tabIndex={-1} aria-label={p("set.openList")} render={<ComboboxTrigger />} /></InputGroupAddon>
      </ComboboxInput>
      <ComboboxContent align="end">
        <ComboboxEmpty>{p("set.noneSuch")}</ComboboxEmpty>
        <ComboboxList>{(item: Item) => <ComboboxItem key={item.value} value={item}>{item.label}</ComboboxItem>}</ComboboxList>
      </ComboboxContent>
    </Combobox>
  );
}
