// On paper a link cannot be followed, so its address is printed after it, except where the link's text
// is that address already, or where it leads nowhere a reader can go. styles.css prints it.

const PRINTABLE = /^(https?:|mailto:)/i;

const bare = (s: string) =>
  s
    .trim()
    .toLowerCase()
    .replace(/^(https?:\/\/|mailto:)/, "")
    .replace(/^www\./, "")
    .replace(/\/+$/, "");

/** The address to print after a link whose text is `text`, or `null` when it would not
 * help. `mailto:` prints as the bare address. */
export function printHref(href: string | null | undefined, text: string): string | null {
  if (!href || !PRINTABLE.test(href)) return null;
  if (bare(href) === bare(text)) return null;
  return href.toLowerCase().startsWith("mailto:") ? href.slice("mailto:".length) : href;
}

/** The attribute styles.css reads (`a[data-print-href]::after`). */
export const PRINT_HREF_ATTR = "data-print-href";

/** Mark every link inside `root` with the address styles.css prints after it. Run just
 * before printing, so a document revised since the page loaded is marked as it is now. */
export function markLinksForPrint(root: ParentNode): void {
  root.querySelectorAll("a[href]").forEach((a) => {
    const shown = printHref(a.getAttribute("href"), a.textContent ?? "");
    if (shown) a.setAttribute(PRINT_HREF_ATTR, shown);
    else a.removeAttribute(PRINT_HREF_ATTR);
  });
}
