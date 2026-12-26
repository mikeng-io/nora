import { Check, ChevronDown, Search, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type ChangeEvent, type RefObject } from "react";
import { flushSync } from "react-dom";
import { t } from "../i18n";
import { composing } from "../shell/keys";
import { useModal } from "../shell/modal";
import { countries, dialOf, digits, firstCountry, flag, keepCountry, moved, nameOf, search, sentAs, settled, written, type CountryCode, type Written } from "./phone";

/** What was written so far. `sent` is the number as it goes to Nora, or null while it cannot be one of `named`. */
export type Phone = Written & { sent: string | null; named: string };

/** A phone number in two parts: its country, from a list that can be searched, and the number as people write it there. */
export default function PhoneField({ id, value, onChange, field }: { id: string; value: Phone | null; onChange: (next: Phone) => void; field: RefObject<HTMLInputElement | null> }) {
  const now: Written = value ?? { country: firstCountry(), text: "" };
  const [open, setOpen] = useState(false);
  const both = useRef<HTMLDivElement>(null);
  /** How many digits stand before the caret, to be put there again once they are grouped anew. */
  const caret = useRef<number | null>(null);
  useLayoutEffect(() => {
    const el = field.current, before = caret.current;
    caret.current = null;
    if (!el || before === null || document.activeElement !== el) return;
    let at = 0;
    for (let left = before; left > 0 && at < el.value.length; at++) if (/[\d+]/.test(el.value[at]!)) left--;
    el.setSelectionRange(at, at);
  });

  const put = (next: Written) => {
    if (next.country !== now.country) keepCountry(next.country);
    onChange({ ...next, sent: sentAs(next), named: `${nameOf(next.country)} (+${dialOf(next.country)})` });
  };
  const type = ({ target, nativeEvent }: ChangeEvent<HTMLInputElement>) => {
    const { isComposing, inputType } = nativeEvent as InputEvent, was = digits(now.text);
    // What a keyboard is still putting together is left as it is.
    if (isComposing) return put({ country: now.country, text: target.value });
    let number = digits(target.value), before = digits(target.value.slice(0, target.selectionStart ?? undefined)).length;
    // Only what stands between two groups was taken away, which would come back at once, so the digit beside it goes.
    if (number === was && inputType?.startsWith("deleteContent")) {
      if (inputType !== "deleteContentForward") before = Math.max(0, before - 1);
      number = number.slice(0, before) + number.slice(before + 1);
    }
    const next = written(number, now.country);
    // Pasted, or filled in by the browser. Whoever types one with its country's code sees it change only once they leave the field.
    const whole = number.length > was.length + 1 ? settled(next) : next;
    caret.current = before === number.length ? digits(whole.text).length : before;
    put(whole);
  };
  const choose = (country: CountryCode) => {
    flushSync(() => setOpen(false));
    keepCountry(country);
    put(moved(now, country));
    field.current?.focus();
  };

  return (
    <div className="phone" ref={both}>
      <button type="button" className="dial" aria-haspopup="dialog" aria-expanded={open} aria-label={t("phone.country", { country: nameOf(now.country), code: `+${dialOf(now.country)}` })} onClick={() => setOpen(true)}>
        <span className="flagged" aria-hidden="true">{flag(now.country)}</span>
        <span>+{dialOf(now.country)}</span>
        <ChevronDown className="i" aria-hidden="true" />
      </button>
      <input ref={field} id={id} type="tel" autoComplete="tel" value={now.text} onChange={type} onCompositionEnd={(e) => put(written(e.currentTarget.value, now.country))} onBlur={() => now.text.startsWith("+") && put(settled(now))} required />
      {open && <Countries beside={both} chosen={now.country} choose={choose} close={() => setOpen(false)} />}
    </div>
  );
}

/** How high the list is beside the field, and how far from it. */
const HIGH = 380, GAP = 6;

/** The list of countries: beside the field, and on a phone all of the page that the keyboard leaves. */
function Countries({ beside, chosen, choose, close }: { beside: RefObject<HTMLElement | null>; chosen: CountryCode; choose: (country: CountryCode) => void; close: () => void }) {
  const box = useRef<HTMLDialogElement>(null), list = useRef<HTMLUListElement>(null);
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  // The one that is chosen is read first, and the others by name.
  const shown = text.trim() ? search(text) : countries().toSorted((a, b) => Number(b.code === chosen) - Number(a.code === chosen));
  useLayoutEffect(() => {
    const el = box.current!, view = window.visualViewport;
    const place = () => {
      const by = beside.current!.getBoundingClientRect(), high = view?.height ?? innerHeight, top = view?.offsetTop ?? 0;
      const under = high + top - by.bottom - GAP * 2, over = by.top - top - GAP * 2, below = under >= Math.min(HIGH, over);
      const set = { "--x": by.left, "--w": by.width, "--tall": Math.min(HIGH, below ? under : over), "--under": below && by.bottom + GAP, "--over": !below && innerHeight - by.top + GAP, "--top": top, "--high": high };
      for (const [name, px] of Object.entries(set)) el.style.setProperty(name, px === false ? "auto" : `${px}px`);
    };
    place();
    const on = [[window, "resize"], [window, "scroll"], [view, "resize"], [view, "scroll"]] as const;
    for (const [who, what] of on) who?.addEventListener(what, place, true);
    return () => { for (const [who, what] of on) who?.removeEventListener(what, place, true); };
  }, [beside]);
  useModal(box);
  useEffect(() => { list.current?.children[at]?.scrollIntoView?.({ block: "nearest" }); }, [at, text]);
  // Escape closes the list by itself, and not the window that the field may stand in too.
  return (
    <dialog ref={box} className="countries" aria-label={t("phone.list")} onKeyDown={(e) => { if (e.key === "Escape") e.stopPropagation(); }} onClose={close} onClick={(e) => e.target === box.current && close()}>
      <div className="jumpin">
        <Search className="i" aria-hidden="true" />
        <input
          type="text" role="combobox" aria-label={t("phone.search")} aria-expanded="true" aria-autocomplete="list" aria-controls="countries" aria-activedescendant={shown[at] && `country-${shown[at].code}`}
          autoComplete="off" autoCorrect="off" spellCheck={false} enterKeyHint="done" placeholder={t("phone.search")} value={text}
          onChange={(e) => (setText(e.target.value), setAt(0))}
          onKeyDown={(e) => {
            if (composing(e.nativeEvent)) return;
            const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
            if (step && shown.length) (e.preventDefault(), setAt((at + step + shown.length) % shown.length));
            // It stands in a form, which it must not send.
            else if (e.key === "Enter") { e.preventDefault(); if (shown[at]) choose(shown[at].code); }
          }}
        />
        <button type="button" className="ib" aria-label={t("phone.close")} onClick={close}><X className="i" aria-hidden="true" /></button>
      </div>
      <ul id="countries" role="listbox" aria-label={t("phone.list")} ref={list}>
        {shown.map((c, n) => (
          <li key={c.code} id={`country-${c.code}`} role="option" aria-selected={n === at} onPointerMove={() => setAt(n)} onClick={() => choose(c.code)}>
            <span className="flagged" aria-hidden="true">{flag(c.code)}</span>
            <span className="cn">{c.name}</span>
            {c.code === chosen && <Check className="i" aria-hidden="true" />}
            <span className="soft">+{c.dial}</span>
          </li>
        ))}
      </ul>
      <p className="soft small" role="status">{!shown.length && t("documents.noneFound")}</p>
    </dialog>
  );
}
