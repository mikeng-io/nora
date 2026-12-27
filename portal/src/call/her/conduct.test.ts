import { expect, test } from "vitest";
import { conduct, type Stage } from "./conduct";

/** Her, with a clock that is turned by hand, and what her body and the page were told. */
function her() {
  let now = 0;
  const did: string[] = [], shown: string[] = [];
  const say = (name: string) => (...a: unknown[]) => void did.push([name, ...a.filter((v) => typeof v !== "number").flat()].join(" "));
  const stage: Stage = { gesture: say("gesture"), drop: say("drop"), close: say("close"), seek: say("seek"), found: say("found"), take: say("take"), letGo: say("letGo") };
  const c = conduct((mood, seeking) => shown.push(seeking ? "seeking" : mood), () => now);
  const pass = (seconds: number) => { for (let k = 0; k < seconds * 20; k++) { now += 0.05; c.tick(); } };
  const since = (work: () => void) => { did.length = shown.length = 0; work(); return { did: [...did], shown: [...shown] }; };
  return { c, stage, pass, since };
}

test("she opens as she gets a body, and greets once she is on the line, whichever is first", () => {
  const one = her();
  expect(one.since(() => one.c.on(one.stage)).did).toEqual(["close"]);
  expect(one.since(() => one.c.opened()).did).toEqual(["gesture wave"]);
  const two = her();
  two.c.opened();
  expect(two.since(() => two.c.on(two.stage)).did).toEqual(["close", "gesture wave"]);
});

test("she listens while the person speaks, nods when they stop, and thinks until her sound is there", () => {
  const { c, stage, since } = her();
  c.on(stage);
  expect(since(() => c.speaking(true)).shown).toEqual(["listening"]);
  expect(since(() => c.speaking(false))).toEqual({ did: ["gesture nod"], shown: ["thinking"] });
  expect(since(() => c.talks(true)).shown).toEqual(["speaking"]);
  expect(since(() => c.talks(false)).shown).toEqual(["awake"]);
});

test("spoken over, she gives the word; stopped by nobody's voice, she falls silent", () => {
  const { c, stage, since } = her();
  c.on(stage);
  c.talks(true);
  expect(since(() => c.speaking(true)).did).toContain("gesture yield");
  c.talks(true);
  expect(since(() => c.stopped()).shown).toEqual(["awake"]);
});

test("the words of a look stay long enough to be read, and those of what she found go into her as she says it", () => {
  const { c, stage, pass, since } = her();
  c.on(stage);
  expect(since(() => c.looking("1", ["dinner", "Wednesday"]))).toEqual({ did: ["seek dinner Wednesday"], shown: ["seeking"] });
  expect(since(() => { c.looked("1", "found", ["Theo"]); pass(1); }).did).toEqual([]);
  expect(since(() => pass(1)).did).toEqual(["found Theo", "gesture idea"]);
  c.talks(true);
  expect(since(() => pass(2)).did).toContain("take");
  expect(c.seeking).toBe(false);
});

test.each([["nothing", ["letGo", "gesture shrug"]], ["unavailable", ["letGo"]]] as const)("a look that ends with %s lets its words go, and only what is not there has her shrug", (outcome, does) => {
  const { c, stage, pass, since } = her();
  c.on(stage);
  c.looking("1", []);
  expect(since(() => { c.looked("1", outcome, []); pass(2); }).did).toEqual(does);
});

test("while one of two looks goes on she is still looking", () => {
  const { c, pass } = her();
  c.looking("1", []);
  c.looking("2", []);
  c.looked("1", "nothing", []);
  pass(3);
  expect(c.seeking).toBe(true);
  c.looked("2", "nothing", []);
  pass(3);
  expect(c.seeking).toBe(false);
});

test("a gesture comes at its word while she speaks, and none that is close behind another", () => {
  const { c, stage, pass, since } = her();
  c.on(stage);
  c.line("a", "Hello Ines, thank you.");
  c.talks(true);
  expect(since(() => pass(3)).did).toEqual(["gesture wave"]);
  c.line("a", "Hello Ines, thank you. That was long ago and I do remember it");
  expect(since(() => pass(4)).did).toEqual(["gesture heart"]);
});

test("one who has nothing to say is awake again after a while, but not while she looks something up", () => {
  const { c, pass } = her();
  c.speaking(true);
  c.speaking(false);
  pass(8);
  expect(c.mood).toBe("thinking");
  pass(2);
  expect(c.mood).toBe("awake");
  c.looking("1", []);
  pass(20);
  expect(c.mood).toBe("thinking");
});
