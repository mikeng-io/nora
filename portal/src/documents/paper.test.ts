import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { onPaper } from "../shell/dark";
import { preparing, print } from "./paper";

// Not every browser waits until the paper is dealt with.
const printed = vi.fn();
const parts = () => [...document.querySelectorAll("[data-drawing]")];
const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms);
const off = () => onPaper.set(false);
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("print", printed.mockClear());
  document.body.innerHTML = `<div class="docsheet">${"<i data-drawing></i>".repeat(4)}</div>`;
});
afterEach(async () => {
  off();
  await pass(1_000);
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("the page is printed once its last map is drawn, however long all of them take", async () => {
  void print();
  for (const part of parts()) {
    await pass(12_000);
    expect([printed.mock.calls.length, preparing.get(), onPaper.get()]).toEqual([0, true, true]);
    part.remove();
  }
  await pass(200);
  expect([printed.mock.calls.length, preparing.get()]).toEqual([1, false]);
});

test("one that never comes is not waited for without end, and asking again meanwhile prints nothing twice", async () => {
  void print();
  await pass(5_000);
  void print();
  parts()[0]!.remove();
  await pass(14_000);
  expect(printed).not.toHaveBeenCalled();
  await pass(2_000);
  expect([printed.mock.calls.length, preparing.get()]).toEqual([1, false]);
  await pass(60_000);
  expect(printed).toHaveBeenCalledTimes(1);
});

test("a document that is still being read is waited for", async () => {
  document.body.innerHTML = '<div class="docsheet waiting"></div>';
  void print();
  await pass(3_000);
  expect(printed).not.toHaveBeenCalled();
  document.body.innerHTML = '<div class="docsheet"></div>';
  await pass(200);
  expect(printed).toHaveBeenCalledTimes(1);
});

test("whoever leaves the page while it is made ready has no other page printed", async () => {
  void print();
  await pass(1_000);
  off();
  await pass(200);
  expect(preparing.get()).toBe(false);
  await pass(60_000);
  expect(printed).not.toHaveBeenCalled();
});
