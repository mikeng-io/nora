import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { arrive, toPage } from "./arrive";

const page = (inside: string) => { document.body.innerHTML = `<nav><a href="#">Threads</a></nav><main>${inside}</main><textarea></textarea>`; };
const at = () => { const e = document.activeElement!; return e.tagName === "BODY" ? "nowhere" : e.tagName.toLowerCase(); };
const drawn = () => new Promise((go) => setTimeout(go));

beforeEach(() => page("<h1>One</h1><a href='#'>on</a>"));
afterEach(() => { document.body.replaceChildren(); dispatchEvent(new Event("keydown")); });

test("a page that opened has the focus on its heading, from the menu as from a link that is gone", () => {
  document.querySelector("a")!.focus();
  arrive();
  expect(at()).toBe("h1");
  page("<h1>Two</h1>");
  arrive();
  expect(document.activeElement!.textContent).toBe("Two");
});

test("one that is still being read has it as soon as it says what it is called, unless somebody has gone on by then", async () => {
  page("<p>…</p>");
  arrive();
  expect(at()).toBe("main");
  document.querySelector("main")!.innerHTML = "<h1>Late</h1>";
  await drawn();
  expect(at()).toBe("h1");

  page("<p>…</p>");
  arrive();
  document.querySelector("textarea")!.focus();
  document.querySelector("main")!.innerHTML = "<h1>Later</h1>";
  await drawn();
  expect(at()).toBe("textarea");
});

test.each(["<input>", "<textarea></textarea>", "<div contenteditable tabindex='0'></div>"])("whoever is writing in %s goes on writing, whatever page opens beside it", (field) => {
  document.body.insertAdjacentHTML("beforeend", field);
  const written = document.body.lastElementChild as HTMLElement;
  written.focus();
  arrive();
  expect(document.activeElement).toBe(written);
});

test("under an open conversation the page takes nothing from it", () => {
  document.querySelector("main")!.setAttribute("inert", "");
  document.querySelector("textarea")!.focus();
  arrive();
  expect(at()).toBe("textarea");
});

test("only somebody who goes by keys is shown where the focus is", () => {
  const focus = vi.spyOn(HTMLElement.prototype, "focus");
  toPage();
  dispatchEvent(new Event("pointerdown"));
  toPage();
  expect(focus.mock.calls.map(([how]) => (how as { focusVisible?: boolean }).focusVisible)).toEqual([undefined, false]);
  focus.mockRestore();
});
