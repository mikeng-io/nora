// Reads a stored document's older vocabulary as blocks (docs/design/documents/catalog.md#the-translator).
// It is total and has no opinion: everything the old form accepts has a place here, and nothing is
// dropped, shortened, reordered or merged.
import type { Mark, Node, Root } from "../blocks/blocks";
import type { DocumentNode, DocumentSpec, Props } from "./catalog";

const MARK = { neutral: undefined, info: "note", success: "good", warning: "care", danger: "risk" } as const satisfies Record<Props<"Badge">["tone"], Mark | undefined>;
const ANSWER = { confirmed: "yes", pending: "maybe", declined: "no" } as const;

/** Code as Markdown writes it, inside a fence longer than any in the code. Its language is spelled in codes, so that all of it is read as the name. */
function fenced({ language, text }: Props<"Code">): string {
  const longest = (sign: string) => Math.max(2, ...text.split(new RegExp(`[^${sign}]+`)).map((run) => run.length));
  const fence = longest("~") > longest("`") ? "`".repeat(longest("`") + 1) : "~".repeat(longest("~") + 1);
  const named = language?.replace(/\s+/g, " ").replace(/[!-/:-@[-`{-~]/g, (c) => `&#${c.charCodeAt(0)};`) ?? "";
  return `${fence}${named}\n${text}\n${fence}`;
}

type Old = { [N in Exclude<DocumentNode["type"], "Page">]: { type: N; props: Props<N>; children?: DocumentNode[] } }[Exclude<DocumentNode["type"], "Page">];

/** `inside` a panel nothing draws another, so what was a card there is a heading over its parts. */
function block(given: DocumentNode, inside: boolean): Node {
  const { type, props, children = [] } = given as unknown as Old;
  const parts = (within: boolean) => children.map((child) => block(child, within));
  switch (type) {
    case "Section": return { type, props, children: parts(inside) };
    case "Grid": return { type, props, children: parts(true) };
    case "Card": {
      const held: Node = { type: "Section", props: { title: props.title, text: props.description }, children: parts(true) };
      return inside ? held : { type: "Grid", props: { columns: 1 }, children: [held] };
    }
    case "Markdown": return { type: "Text", props };
    case "Code": return { type: "Text", props: { text: fenced(props) } };
    case "Stat": return { type: "Figure", props: { label: props.label, value: props.value, detail: props.detail, mark: MARK[props.tone] } };
    // Info is what a progress has when nothing was said of it.
    case "Progress": return { type: "Figure", props: { label: props.label, value: props.value, target: props.max, detail: props.detail, mark: props.tone === "info" ? undefined : MARK[props.tone] } };
    case "Countdown": return { type: "Figure", props };
    case "KeyValue": return { type: "Facts", props: { items: props.items.map(({ key, value }) => ({ label: key, value })) } };
    case "Badge": return { type: "Facts", props: { items: [{ value: props.text, mark: MARK[props.tone] }] } };
    case "Checklist": return { type: "List", props: { title: props.title, rows: props.items.map(({ text, note, owner }) => ({ title: text, note, who: owner, tick: true })) } };
    case "Contact": return { type: "List", props: { rows: props.items.map(({ name, role, phone, note }) => ({ title: name, role, call: phone, note })) } };
    case "Sources": return { type: "List", props: { rows: props.items.map(({ title, url, asOf, note }) => ({ title, link: url, read: asOf, note })) } };
    case "Seating": return {
      type: "List", props: {
        title: props.caption, seats: props.capacity,
        groups: props.tables.map((t) => ({ title: t.name, note: t.label, rows: t.seats.map(({ name, role, note, status }) => ({ title: name, role, note, answer: status ? ANSWER[status] : "none" })) })),
      },
    };
    case "Timeline": return { type: "Plan", props: { stops: props.items.map(({ label, title, text, people, tone }) => ({ title, when: label, text, who: people, mark: tone && MARK[tone] })) } };
    case "Image": return { type: "Pictures", props: { items: [props] } };
    case "Schedule": return {
      type, props: { ...props, lanes: props.lanes.map(({ name, blocks }) => ({ name, blocks: blocks.map(({ tone, ...b }) => ({ ...b, mark: tone && MARK[tone] })) })) },
    };
    case "Callout": return { type: "Note", props: { title: props.title, text: props.text, mark: MARK[props.tone] } };
    case "Accordion": return { type: "More", props };
    case "Mermaid": return { type: "Diagram", props };
    case "Table": case "Chart": case "Map": return { type, props } as Node;
  }
}

/** A document that the old form accepted, in blocks. */
export const translate = ({ root }: DocumentSpec): Root => ({ type: "Page", props: root.props, children: root.children.map((child) => block(child, false)) });
