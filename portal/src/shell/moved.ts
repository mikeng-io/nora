/** The pages of the portal that stood here before this one, and where each of them is now. */
const NOW: [RegExp, string][] = [
  [/^\/(today|threads)$/, "/"],
  [/^\/(map|people)$/, "/circle"],
  [/^\/(memory|nora\/memory|account(\/.*)?)$/, "/you"],
  [/^\/(artifacts|downloads)$/, "/documents?tab=files"],
  [/^\/nora\/\w+$/, "/nora"],
  [/^\/login$/, "/sign-in"],
  [/^(\/documents\/[^/]+)\/history$/, "$1"],
  [/^(\/documents\/[^/]+)\/revisions\/(\d+)$/, "$1?version=$2"],
];

/** What stood under Manage, by the part of it that an address names. */
const MANAGED: Record<string, string> = { rooms: "/panel/rooms", nora: "/panel/instance" };

/** Where an old address leads now, or null where there never was a page. Links in chats, bookmarks and installed apps still hold them,
    most with a language in front, which this device chooses for itself. */
export function moved(href: string): string | null {
  const { pathname, search, hash } = new URL(href, location.origin);
  // Two strokes at the front would name another site.
  const path = pathname.replace(/^\/(en|zh-Hant)(?=\/|$)/i, "").replace(/\/+/g, "/").replace(/\/$/, "") || "/";
  // Where there is room for the board, one person's address was that of the board with their name in its question.
  const asked = new URLSearchParams(search), who = path === "/panel/people" && asked.get("who");
  if (who) {
    asked.delete("who");
    return `${path}/${encodeURIComponent(who)}${asked.size ? `?${asked}` : ""}${hash}`;
  }
  if (path === "/manage") return MANAGED[new URLSearchParams(search).get("view") ?? ""] ?? "/panel/people";
  // The list of what happened has another name now, and is the same list.
  if (/^\/panel\/activity(\/|$)/.test(path)) return path.replace("activity", "audit-log") + search + hash;
  const known = NOW.find(([old]) => old.test(path));
  // What was asked of a page that is another one now means nothing to that. A sign-in still knows where somebody was going.
  if (known) return path.replace(...known) + (path === "/login" ? search : "");
  return path === pathname ? null : path + search + hash;
}
