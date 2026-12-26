// Where the words the graph begins with stand. What moves over the picture on every frame asks for it, so it is measured only when it may have changed.
export type Box = { left: number; top: number; right: number; bottom: number };

const known = new WeakMap<HTMLElement, Box>(), watched = new WeakSet<Element>();
/** Forgets the place of a heading whose size, or whose page's size, changed. */
let seen: ResizeObserver | undefined;
const watcher = () => (seen ??= new ResizeObserver((all) => all.forEach(({ target }) => known.delete((target.matches(".ghead") ? target : target.querySelector(":scope > .ghead")) as HTMLElement))));

/** The heading with its text and its list, as far as they reach. Nothing while it is away. */
export function headOf(graph: HTMLElement | null | undefined): Box | null {
  const head = graph?.querySelector<HTMLElement>(":scope > .ghead");
  if (!head || (graph!.hasAttribute("data-near") && !graph!.hasAttribute("data-bare"))) return null;
  for (const el of [graph!, head]) if (!watched.has(el)) (watched.add(el), watcher().observe(el));
  let box = known.get(head);
  if (!box) {
    const right = Math.max(0, ...[...head.children].map((e) => (e as HTMLElement).offsetLeft + (e as HTMLElement).offsetWidth));
    known.set(head, (box = { left: head.offsetLeft, top: head.offsetTop, right: head.offsetLeft + right, bottom: head.offsetTop + head.offsetHeight }));
  }
  return box;
}
