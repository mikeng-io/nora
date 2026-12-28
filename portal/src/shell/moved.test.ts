import { expect, test } from "vitest";
import { moved } from "./moved";

test("an address of the portal before this one leads to where the thing is now, with or without a language in front", () => {
  const now = {
    "/today": "/", "/map?person=a": "/circle?person=a", "/people": "/circle", "/memory": "/you", "/nora/memory": "/you", "/account": "/you", "/account/link-requests/a": "/you",
    "/artifacts": "/documents?tab=files", "/artifacts/a1": "/files/a1", "/downloads/": "/documents?tab=files", "/nora/abilities?q=a": "/nora?q=a", "/login?next=%2Fzh-Hant%2Fmap": "/sign-in?next=%2Fzh-Hant%2Fmap",
    "/status": "/health", "/status/": "/health", "/documents/a1/history": "/documents/a1", "/documents/a1/revisions/3": "/documents/a1?version=3",
  };
  for (const [old, to] of Object.entries(now)) for (const before of ["", "/en", "/zh-Hant"]) expect([before + old, moved(before + old)]).toEqual([before + old, to]);
});

test("what an old address asked for goes along, but for what the new one says itself", () => {
  const now = {
    "/status?talk": "/health?talk=", "/status?over=platform.signal&talk=1#days": "/health?over=platform.signal&talk=1#days", "/today?talk&who=person-theo": "/?talk=&who=person-theo", "/account?view=control": "/you?view=control",
    "/artifacts?tab=archived&room=room-1": "/documents?tab=files&room=room-1", "/documents/a1/revisions/3?version=9&slide=2": "/documents/a1?version=3&slide=2", "/manage?view=rooms&talk": "/panel/rooms?talk=", "/manage?who=person-theo": "/panel/people?who=person-theo",
  };
  for (const [old, to] of Object.entries(now)) for (const before of ["", "/en", "/zh-Hant"]) expect([before + old, moved(before + old)]).toEqual([before + old, to]);
});

test("what stood under Manage leads to its page of the control panel", () => {
  expect(["/manage", "/manage?view=rooms", "/manage?view=nora", "/manage?view=x", "/en/manage"].map(moved)).toEqual(["/panel/people", "/panel/rooms", "/panel/instance", "/panel/people", "/panel/people"]);
});

test("the list of what happened leads on by its new name, with what was chosen there", () => {
  expect(["/panel/activity", "/panel/activity?outcome=failed&page=2", "/en/panel/activity/pass-wake%3Aa1#b", "/panel/activity-of-old"].map(moved)).toEqual(["/panel/audit-log", "/panel/audit-log?outcome=failed&page=2", "/panel/audit-log/pass-wake%3Aa1#b", null]);
});

test("a set-up step leads on to its address without a low line", () => {
  expect(["/panel/set-up/own_account", "/en/panel/set-up/second_model", "/panel/set-up/own-account"].map(moved)).toEqual(["/panel/set-up/own-account", "/panel/set-up/second-model", null]);
});

test("what still has its address only loses the language, and an address that never was one stays unknown", () => {
  expect(["/en", "/zh-Hant/", "/zh-Hant/documents/a1?slide=2#b", "/en/files/a1", "/en/nowhere"].map(moved)).toEqual(["/", "/", "/documents/a1?slide=2#b", "/files/a1", "/nowhere"]);
  expect(["/en//evil.example", "/zh-Hant/\\\\evil.example/a", "/en///"].map(moved)).toEqual(["/evil.example", "/evil.example/a", "/"]);
  expect(["/nowhere", "/settings/more", "/today/more", "/english"].map(moved)).toEqual([null, null, null, null]);
});

test("one person has one address, and the one the board had before leads to it, with what narrowed the list", () => {
  expect([
    "/panel/people?who=person_3f9a1c2b4d5e6f708192", "/panel/people?group=unit_9b2d&who=person_3f9a1c2b4d5e6f708192#instance", "/zh-Hant/panel/people?who=anyone", "/panel/people?group=unit_9b2d",
  ].map((old) => moved(old) ?? "stays")).toEqual([
    "/panel/people/person_3f9a1c2b4d5e6f708192", "/panel/people/person_3f9a1c2b4d5e6f708192?group=unit_9b2d#instance", "/panel/people/anyone", "stays",
  ]);
});
