/** The pages of the portal that stood here before this one, and where each of them is now. */
const NOW: [RegExp, string][] = [
  [/^\/(today|threads)$/, "/"],
  [/^\/(map|people)$/, "/circle"],
  [/^\/(memory|nora\/memory|account(\/.*)?)$/, "/you"],
  [/^\/(artifacts|downloads)$/, "/documents?tab=files"],
  [/^\/artifacts\/([^/]+)$/, "/files/$1"],
  [/^\/nora\/\w+$/, "/nora"],
  [/^\/login$/, "/sign-in"],
  [/^\/status$/, "/health"],
  [/^\/panel\/activity(\/.*)?$/, "/panel/audit-log$1"],
  [/^(\/panel\/set-up\/(?:own|second))_(account|model)$/, "$1-$2"],
  [/^(\/documents\/[^/]+)\/history$/, "$1"],
  [/^(\/documents\/[^/]+)\/revisions\/(\d+)$/, "$1?version=$2"],
];

/** The way to where it is now, with what the old address asked for: a page reads what it knows of it and leaves the rest. What the new address says itself holds. */
function onward(to: string, asked: URLSearchParams, hash: string): string {
  const [page, own = ""] = to.split("?");
  for (const key of new URLSearchParams(own).keys()) asked.delete(key);
  const search = [own, asked.toString()].filter(Boolean).join("&");
  return page + (search && `?${search}`) + hash;
}

/** What stood under Manage, by the part of it that an address names. */
const MANAGED: Record<string, string> = { rooms: "/panel/rooms", nora: "/panel/instance" };

/** Where an old address leads now, or null where there never was a page. Links in chats, bookmarks and installed apps still hold them,
    most with a language in front, which this device chooses for itself. */
export function moved(href: string): string | null {
  const { pathname, search, hash } = new URL(href, location.origin), asked = new URLSearchParams(search);
  // Two strokes at the front would name another site.
  const path = pathname.replace(/^\/(en|zh-Hant)(?=\/|$)/i, "").replace(/\/+/g, "/").replace(/\/$/, "") || "/";
  if (path === "/manage") {
    const view = asked.get("view") ?? "";
    asked.delete("view");
    return onward(MANAGED[view] ?? "/panel/people", asked, hash);
  }
  // Where there is room for the board, one person's address was that of the board with their name in its question.
  const who = path === "/panel/people" && asked.get("who");
  if (who) {
    asked.delete("who");
    return onward(`${path}/${encodeURIComponent(who)}`, asked, hash);
  }
  const known = NOW.find(([old]) => old.test(path));
  if (known) return onward(path.replace(...known), asked, hash);
  return path === pathname ? null : path + search + hash;
}
