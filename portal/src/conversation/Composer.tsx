import { ComposerPrimitive, ThreadPrimitive, useAuiState, unstable_useTriggerPopoverScopeContext as usePopover, type TriggerAdapter } from "@assistant-ui/react";
import { useQuery } from "@tanstack/react-query";
import { useRouterState } from "@tanstack/react-router";
import { ArrowDown, ArrowUp, AtSign, CornerDownRight, FileText, MapPin, Reply, UserRound, X } from "lucide-react";
import { memo, useEffect, useMemo, useRef, useState, type ClipboardEvent, type CSSProperties, type KeyboardEvent, type RefObject } from "react";
import { flushSync } from "react-dom";
import { CallEnded, CallKey } from "../call/CallKey";
import { sampled } from "../api/demo";
import { api, read } from "../api/client";
import type { AskedAbout } from "../api/proposed";
import { q } from "../api/queries";
import { t, type MessageKey } from "../i18n";
import { Spool } from "../shell/icons";
import { matching, useNamed } from "../shell/records";
import { useMe } from "../shell/session";
import { Waiting } from "../shell/states";
import { bringFiles, sentAlong, useAllHeld, useLimits, withWords } from "./files";
import { Clip, Speak, Speaking, Tray } from "./Tray";
import { Wrote } from "./Wrote";
import { noted } from "../graph/words";
import { called } from "../threads/called";
import { threadQuery } from "../threads/data";
import { ReadNotice } from "../threads/ReadNotice";
import { talk } from "./state";
import { point as answer, say, unsent } from "./unsent";
import { voice } from "./voice";

/** Suggestions follow the place the conversation was opened over. */
function suggestions(path: string): MessageKey[] {
  // They ask about the sample's own people and places.
  if (!sampled) return [];
  if (path.startsWith("/circle") || path.startsWith("/people")) return ["talk.suggest.nearest", "talk.suggest.leftHill"];
  if (path.startsWith("/you")) return ["talk.suggest.mornings"];
  return ["talk.suggest.whyHarbour", "talk.suggest.late"];
}

const MARKS = { thread: Spool, document: FileText, person: UserRound, place: MapPin, row: CornerDownRight };
/** What a line or the words being typed are about: by its name, or by its kind where no name is told. */
export function About({ about }: { about: AskedAbout }) {
  const Mark = MARKS[about.kind];
  return (
    <span className="about">
      <Mark className="i" aria-hidden="true" />
      {about.label ? <><span className="sr">{t("talk.about")} </span><span>{about.label}</span></> : <span>{t(`talk.about.${about.kind}`)}</span>}
    </span>
  );
}

/** What the words being typed are about. The device keeps no name, so after a reload it is read again from where it stands. */
function Picked({ about }: { about: AskedAbout }) {
  const { kind, id, label } = about, lost = !label;
  const thread = useQuery({ ...threadQuery(id), enabled: lost && kind === "thread" }), paper = useQuery({ ...q.document(id), enabled: lost && kind === "document" });
  const row = useQuery({ queryKey: ["graph", "asked", id], queryFn: () => read(api.GET("/v1/graph/holdings/{id}", { params: { path: { id } } })), enabled: lost && kind === "row" });
  const name = { thread: thread.data?.payload && called(thread.data.payload), document: paper.data?.payload?.title, row: row.data?.payload && (noted(row.data.payload) ? called(row.data.payload) : row.data.payload.text), person: null, place: null }[kind];
  return <About about={{ kind, id, label: label || name || "" }} />;
}

/** Past the last name the arrow keys come to what asks again for the others. The box keeps its words and its list meanwhile. */
function toAgain(e: KeyboardEvent<HTMLElement>) {
  const step = { ArrowDown: "nextElementSibling", ArrowUp: "previousElementSibling" }[e.key] as "nextElementSibling" | undefined;
  const again = document.querySelector<HTMLElement>(".points .note button:not(:disabled)");
  if (!step || !again || e.nativeEvent.isComposing || again.closest(".points")!.querySelector("[data-highlighted]")?.[step]?.matches("button")) return;
  e.preventDefault();
  again.focus();
}
const toBox = () => document.getElementById("say")?.focus({ preventScroll: true });

/** Types an @ where the cursor is, for a hand that has none on its keys. */
function point() {
  const box = document.getElementById("say") as HTMLTextAreaElement | null;
  if (!box) return;
  box.focus({ preventScroll: true });
  const before = box.value.slice(0, box.selectionStart);
  document.execCommand("insertText", false, !before || /\s$/.test(before) ? "@" : " @");
}

/** Files that were copied go with the message. Words that were copied with a picture of them are pasted as words. */
function pasted(e: ClipboardEvent, take: (files: File[]) => void) {
  const { files, types } = e.clipboardData;
  if (!files.length || types.includes("text/plain")) return;
  e.preventDefault();
  take([...files]);
}

export function Composer({ over }: { /** The words are longer than Nora takes. */ over: boolean }) {
  const about = talk.about.use(), wrote = talk.wrote.use();
  const me = useMe();
  const path = useRouterState({ select: (s) => s.location.pathname });
  // Before anything was said the conversation has examples of its own.
  const empty = useAuiState((s) => s.thread.isEmpty);
  const idle = useRef<(() => void) | null>(null);
  const limits = useLimits(), { files, draft } = unsent.use(), speaking = voice.use().on, ready = useAllHeld() && !speaking, words = !!draft.trim();
  /** Files alone are a message too, which the box itself would not send. */
  const alone = () => {
    if (!ready) return;
    say("", talk.about.get(), unsent.get().answers, withWords());
    sentAlong();
    answer({ about: null, answers: null });
  };
  return (
    <ComposerPrimitive.TriggerPopoverRoot>
      <ComposerPrimitive.Root className="comp" onSubmit={(e) => { if (!words && files.length) { e.preventDefault(); alone(); } }}>
        <ThreadPrimitive.ScrollToBottom className="ib toend" aria-label={t(wrote ? "talk.toNew" : "talk.toEnd")}>
          <ArrowDown className="i" aria-hidden="true" />
          <Wrote />
        </ThreadPrimitive.ScrollToBottom>
        <Pointing idle={idle} />
        {me && !empty && (
          <div className="sug">
            {suggestions(path).map((key) => <ThreadPrimitive.Suggestion key={key} prompt={t(key)} send clearComposer={false}>{t(key)}</ThreadPrimitive.Suggestion>)}
          </div>
        )}
        <ComposerPrimitive.Quote className="ctx">
          <Reply className="i" aria-hidden="true" />
          <ComposerPrimitive.QuoteText className="cut" />
          <ComposerPrimitive.QuoteDismiss className="ib" aria-label={t("talk.quoteClear")}>
            <X className="i" aria-hidden="true" />
          </ComposerPrimitive.QuoteDismiss>
        </ComposerPrimitive.Quote>
        {about && (
          <div className="ctx picked" key={about.kind + about.id}>
            <Picked about={about} />
            <button type="button" className="ib" onClick={() => talk.about.set(null)} aria-label={t("talk.aboutClear")}>
              <X className="i" aria-hidden="true" />
            </button>
          </div>
        )}
        <Tray />
        <Speaking />
        <CallEnded />
        <div className="say">
          <button type="button" className="ib" onClick={point} aria-label={t("talk.point")} title={t(sampled ? "talk.pointHint" : "talk.pointHintFew")}>
            <AtSign className="i" aria-hidden="true" />
          </button>
          {limits && <Clip limits={limits} />}
          <label className="sr" htmlFor="say">{t("talk.placeholder")}</label>
          <ComposerPrimitive.Input id="say" rows={1} maxRows={6} placeholder={t("talk.placeholder")} cancelOnEscape={false} onPaste={(e) => { if (limits) pasted(e, (all) => bringFiles(all, limits)); }} onKeyDown={(e) => { toAgain(e); if ((e.key === "Enter" || e.key === "Tab") && !e.nativeEvent.isComposing && idle.current) flushSync(idle.current); }} unstable_insertNewlineOnTouchEnter />
          {limits && <Speak limits={limits} />}
          <CallKey />
          {/* The box keeps the cursor, or the keyboard of a phone would close after every message. */}
          <button type="submit" className="b pri" aria-label={t("talk.send")} disabled={!ready || over || !(words || files.length)} onPointerDown={(e) => e.preventDefault()}>
            <ArrowUp className="i" aria-hidden="true" />
          </button>
        </div>
      </ComposerPrimitive.Root>
    </ComposerPrimitive.TriggerPopoverRoot>
  );
}

const KINDS = ["person", "thread", "place", "document"] as const;
/** A hand of what matches, some of each kind and kind by kind. */
function deal<T extends { kind: string }>(all: T[], most = 7): T[] {
  const piles = KINDS.map((k) => all.filter((r) => r.kind === k));
  const taken = piles.map(() => 0);
  for (let left = most, was = -1; left && left !== was;) {
    was = left;
    piles.forEach((pile, i) => { if (left && taken[i]! < pile.length) { taken[i]!++; left--; } });
  }
  return piles.flatMap((pile, i) => pile.slice(0, taken[i]));
}

/** Typing @ names what the message is about, out of what this person may see. */
function Pointing({ idle }: { /** Closes the list while there is nothing in it to choose, for it would keep the keys that send a message or leave the box. */ idle: RefObject<(() => void) | null> }) {
  const [{ known, waits, error, partly }, setNamed] = useState<ReturnType<typeof useNamed>>({ known: [], waits: true, error: null, partly: null });
  // They are many reads, so nothing is read before somebody types an @.
  const typed = unsent.use().draft.includes("@");
  const adapter = useMemo((): TriggerAdapter => ({
    categories: () => [],
    categoryItems: () => [],
    search: (typed) => deal(matching(known, typed)).map((r) => ({ id: r.id, type: r.kind, label: r.name })),
  }), [known]);
  return <>
    {typed && <Names give={setNamed} />}
    <ComposerPrimitive.TriggerPopover char="@" adapter={adapter} className="points" aria-label={t("talk.point")}>
      <ComposerPrimitive.TriggerPopover.Action
        removeOnExecute
        onExecute={(item) => talk.about.set({ kind: item.type as AskedAbout["kind"], id: item.id, label: item.label })}
      />
      <Idle idle={idle} />
      <ComposerPrimitive.TriggerPopoverItems>
        {(items) => <>{items.map((item, index) => {
          const record = known.find((r) => r.id === item.id && r.kind === item.type);
          return (
            <ComposerPrimitive.TriggerPopoverItem key={item.type + item.id} item={item} index={index} data-kind={item.type} data-first={items[index - 1]?.type !== item.type || undefined} style={{ "--n": items.length - 1 - index } as CSSProperties}>
              <span className="jm">{record?.mark}</span>
              <span className="jn">{item.label}</span>
              <span className="soft small">{record?.note}</span>
            </ComposerPrimitive.TriggerPopoverItem>
          );
        })}
          <InSight />
          {/* What is found already does not stand as if it were all. */}
          {error ? <div onClick={toBox} onKeyDown={(e) => { if (/^(Arrow(Up|Down)|Escape)$/.test(e.key)) { e.preventDefault(); e.stopPropagation(); toBox(); } }}><ReadNotice error={error} what={t("read.names")} /></div>
            : waits ? (items.length ? <p className="small soft">{t("read.coming", { what: t("read.names") })}</p> : <Waiting what={t("read.names")} many={1} />)
            : partly ? <p className="small soft">{partly}</p>
            : !items.length && <p className="small soft">{t("talk.pointNone")}</p>}
        </>}
      </ComposerPrimitive.TriggerPopoverItems>
    </ComposerPrimitive.TriggerPopover>
  </>;
}

/** Reads the names there are to point at, and gives those of what she can be asked about. The list is another at every drawing, so what it is given to must not draw this again. */
const Names = memo(function Names({ give }: { give: (named: ReturnType<typeof useNamed>) => void }) {
  const { known, waits, error, partly } = useNamed(KINDS);
  useEffect(() => give({ known: known.filter((r) => r.asks), waits, error, partly }), [known, waits, error, partly, give]);
  return null;
});

function Idle({ idle }: { idle: RefObject<(() => void) | null> }) {
  const { open, items, close } = usePopover();
  useEffect(() => { idle.current = open && !items.length ? close : null; });
  return null;
}

/** The row that the arrow keys are on is always in sight. */
function InSight() {
  const at = usePopover().highlightedIndex, here = useRef<HTMLElement>(null);
  useEffect(() => { here.current?.parentElement?.querySelector("[data-highlighted]")?.scrollIntoView({ block: "nearest" }); }, [at]);
  return <i ref={here} hidden />;
}
