import { ComposerPrimitive, ThreadPrimitive, useAuiState, unstable_useTriggerPopoverScopeContext as usePopover, type TriggerAdapter } from "@assistant-ui/react";
import { useRouterState } from "@tanstack/react-router";
import { ArrowDown, ArrowUp, AtSign, CornerDownRight, Reply, X } from "lucide-react";
import { useEffect, useMemo, useRef, type CSSProperties } from "react";
import { sampled } from "../api/demo";
import { refers } from "../api/messages";
import type { AskedAbout } from "../api/proposed";
import { t, type MessageKey } from "../i18n";
import { matching, useRecord, useRecords } from "../shell/records";
import { useMe } from "../shell/session";
import { Wrote } from "./Wrote";
import { talk } from "./state";

/** Suggestions follow the place the conversation was opened over. */
function suggestions(path: string): MessageKey[] {
  // They ask about the sample's own people and places.
  if (!sampled) return [];
  if (path.startsWith("/circle") || path.startsWith("/people")) return ["talk.suggest.nearest", "talk.suggest.leftHill"];
  if (path.startsWith("/you")) return ["talk.suggest.mornings"];
  return ["talk.suggest.whyHarbour", "talk.suggest.late"];
}

export function About({ about }: { about: AskedAbout }) {
  const { record } = useRecord(about.kind === "row" ? "thread" : about.kind, about.id);
  return (
    <span className="about">
      {record?.mark ?? <CornerDownRight className="i" aria-hidden="true" />}
      <span>{about.label || record?.name || t("talk.aboutKept")}</span>
    </span>
  );
}

/** Types an @ where the cursor is, for a hand that has none on its keys. */
function point() {
  const box = document.getElementById("say") as HTMLTextAreaElement | null;
  if (!box) return;
  box.focus({ preventScroll: true });
  const before = box.value.slice(0, box.selectionStart);
  document.execCommand("insertText", false, !before || /\s$/.test(before) ? "@" : " @");
}

export function Composer() {
  const about = talk.about.use(), wrote = talk.wrote.use();
  const me = useMe();
  const path = useRouterState({ select: (s) => s.location.pathname });
  // Before anything was said the conversation has examples of its own.
  const empty = useAuiState((s) => s.thread.isEmpty);
  return (
    <ComposerPrimitive.TriggerPopoverRoot>
      <ComposerPrimitive.Root className="comp">
        <ThreadPrimitive.ScrollToBottom className="ib toend" aria-label={t(wrote ? "talk.toNew" : "talk.toEnd")}>
          <ArrowDown className="i" aria-hidden="true" />
          <Wrote />
        </ThreadPrimitive.ScrollToBottom>
        {refers && <Pointing />}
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
            <About about={about} />
            <button type="button" className="ib" onClick={() => talk.about.set(null)} aria-label={t("talk.aboutClear")}>
              <X className="i" aria-hidden="true" />
            </button>
          </div>
        )}
        <div className="say">
          {refers && <button type="button" className="ib" onClick={point} aria-label={t("talk.point")} title={t("talk.pointHint")}>
            <AtSign className="i" aria-hidden="true" />
          </button>}
          <label className="sr" htmlFor="say">{t("talk.placeholder")}</label>
          <ComposerPrimitive.Input id="say" rows={1} maxRows={6} placeholder={t("talk.placeholder")} cancelOnEscape={false} unstable_insertNewlineOnTouchEnter />
          {/* The box keeps the cursor, or the keyboard of a phone would close after every message. */}
          <ComposerPrimitive.Send className="b pri" aria-label={t("talk.send")} onPointerDown={(e) => e.preventDefault()}>
            <ArrowUp className="i" aria-hidden="true" />
          </ComposerPrimitive.Send>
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
function Pointing() {
  const records = useRecords();
  // A room is where something is said, not something she can be asked about.
  const known = useMemo(() => records.filter((r): r is typeof r & { kind: AskedAbout["kind"] } => r.kind !== "room"), [records]);
  const adapter = useMemo((): TriggerAdapter => ({
    categories: () => [],
    categoryItems: () => [],
    search: (typed) => deal(matching(known, typed)).map((r) => ({ id: r.id, type: r.kind, label: r.name })),
  }), [known]);
  return (
    <ComposerPrimitive.TriggerPopover char="@" adapter={adapter} className="points" aria-label={t("talk.point")}>
      <ComposerPrimitive.TriggerPopover.Action
        removeOnExecute
        onExecute={(item) => talk.about.set({ kind: item.type as AskedAbout["kind"], id: item.id, label: item.label })}
      />
      <ComposerPrimitive.TriggerPopoverItems>
        {(items) => (items.length ? <>{items.map((item, index) => {
          const record = known.find((r) => r.id === item.id && r.kind === item.type);
          return (
            <ComposerPrimitive.TriggerPopoverItem key={item.type + item.id} item={item} index={index} data-kind={item.type} data-first={items[index - 1]?.type !== item.type || undefined} style={{ "--n": items.length - 1 - index } as CSSProperties}>
              <span className="jm">{record?.mark}</span>
              <span className="jn">{item.label}</span>
              <span className="soft small">{record?.note}</span>
            </ComposerPrimitive.TriggerPopoverItem>
          );
        })}<InSight /></> : <p className="small soft">{t("talk.pointNone")}</p>)}
      </ComposerPrimitive.TriggerPopoverItems>
    </ComposerPrimitive.TriggerPopover>
  );
}

/** The row that the arrow keys are on is always in sight. */
function InSight() {
  const at = usePopover().highlightedIndex, here = useRef<HTMLElement>(null);
  useEffect(() => { here.current?.parentElement?.querySelector("[data-highlighted]")?.scrollIntoView({ block: "nearest" }); }, [at]);
  return <i ref={here} hidden />;
}
