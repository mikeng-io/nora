import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, expect, test } from "vitest";
import { PAGES } from "../installable";

/** What stands in the head of the built page, opened at an address. */
const asked = (at: string) => {
  history.replaceState(null, "", at);
  new Function("PAGES", readFileSync(join(import.meta.dirname, "../pager.js"), "utf8"))({ "/manage": ["/assets/ManagePage-1.js", "/assets/copy-1.js"] });
  return [...document.head.querySelectorAll("link")].map((link) => link.getAttribute("href"));
};
afterEach(() => { document.head.replaceChildren(); history.replaceState(null, "", "/"); });

test("the opened page's own code is asked for before the app is there, and no other page's", () => {
  expect([asked("/"), asked("/manage/rooms"), asked("/toString")]).toEqual([[], [], []]);
  expect(asked("/manage?unit=a")).toEqual(["/assets/ManagePage-1.js", "/assets/copy-1.js"]);
});

test("each page that is asked for so is a file that the router loads by itself at that address", () => {
  const router = readFileSync(join(import.meta.dirname, "router.tsx"), "utf8");
  for (const [at, page] of Object.entries(PAGES)) {
    expect([page, existsSync(join(import.meta.dirname, `${page}.tsx`))]).toEqual([page, true]);
    expect(router).toContain(`import("./${page}")`);
    expect(router).toContain(`path: "${at.replace(/^\/panel\/.+/, "/panel/$page")}"`);
  }
});
