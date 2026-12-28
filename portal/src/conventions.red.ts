// What breaks a convention today, under the part of the work that repairs it. A new fault fails the test, and so does
// an entry that nothing shows any more: take it out with the repair. The list only gets shorter.
export const RED: Record<string, string[]> = {
  "part 1: Activity, which becomes the Audit log": [
    "catalogue | en job.reviewing W2 \"her regular look back\"", "catalogue | hans job.reviewing W2 \"定期回顾\"", "catalogue | hant job.reviewing W2 \"定期回顧\"",
    "tools | W1 en a tool shows its code name", "tools | W1 en a tool without a name is not called so", "tools | W1 en a tool without a name shows its code",
    "tools | W1 zh-Hans a tool shows its code name", "tools | W1 zh-Hans a tool without a name shows its code", "tools | W1 zh-Hant-HK a tool shows its code name",
    "tools | W1 zh-Hant-HK a tool without a name shows its code",
  ],
  "part 2: one word for how she is": [
    "/panel | T2 a table without a caption",
  ],
  "part 3: these checks and the sample": [
    "sample | W3 room and group ids",
  ],
  "part 4: connections and rooms": [
    "catalogue | en manage.privatelyNote W2 \"portal\"",
    "catalogue | en manage.privatelyOwn W2 \"portal\"", "catalogue | en manage.shownNote W2 \"portal\"", "catalogue | en manage.sure.shown W2 \"portal\"",
    "catalogue | hans give.look W2 \"这个网站\"", "catalogue | hans manage.privatelyNote W2 \"这个网站\"", "catalogue | hans manage.privatelyOwn W2 \"这个网站\"",
    "catalogue | hans manage.shownNote W2 \"这个网站\"", "catalogue | hans manage.sure.shown W2 \"这个网站\"",
    "catalogue | hant give.look W2 \"這個網站\"",
    "catalogue | hant manage.privatelyNote W2 \"這個網站\"", "catalogue | hant manage.privatelyOwn W2 \"這個網站\"",
    "catalogue | hant manage.shownNote W2 \"這個網站\"", "catalogue | hant manage.sure.shown W2 \"這個網站\"", "catalogue | hant you.may.management.relink W2 \"重新連結\"",
  ],
  "part 5: usage and prices": [
    "/panel/usage | T2 a table without a caption",
    "catalogue | hans use.priceNote W2 \"运营者\"", "catalogue | hant use.priceNote W2 \"營運者\"",
  ],
  "part 6: people and behaviour": [
    "/panel/people | T2 a column without its heading", "/panel/people | T2 a table without a caption",
    "/panel/people/(not there) | T2 a column without its heading", "/panel/people/(not there) | T2 a table without a caption", "/panel/people/person-theo | T2 a column without its heading", "/panel/people/person-theo | T2 a row without its name",
    "/panel/people/person-theo | T2 a table without a caption", "/panel/people/person-theo | W2 \"portal\"", "/panel/people/person-theo | axe heading-order",
    "catalogue | en manage.nora.job.remembering W2 is not \"Reflection\"", "catalogue | hans manage.nora.job.remembering W2 is not \"反思\"",
    "catalogue | hant manage.nora.job.remembering W2 is not \"反思\"",
  ],
  "part 7: pages for everybody, without Files": [
    "/api | S7 more than one h1", "/api | axe heading-order",
    "/api | axe select-name",
    "catalogue | hans settings.notifyRefused W2 \"这个网站\"",
    "catalogue | hant settings.notifyRefused W2 \"這個網站\"",
  ],
  "no part yet": [
    "/panel/instance | A5 the heading is not \"This Nora\"",
    "/panel/instance | A5 the menu does not say \"This Nora\"", "/panel/instance | W1 \"instance\"", "catalogue | en back W2 \"portal\"",
    "catalogue | en page.instance W1 \"instance\"", "catalogue | en page.instance W2 is not \"This Nora\"", "catalogue | hans back W2 \"主页\"", "catalogue | hant back W2 \"主頁\"",
    "conversation | axe heading-order", "links | A2 /panel/set-up/*", "panel menu | W1 \"instance\"", "panel menu | W2 \"portal\"", "panel menu | axe region",
  ],
};
/** What is not waiting for a repair, and why it stays. An entry that no longer applies fails here too. */
export const KEPT: { why: string; faults: string[] }[] = [
  {
    why: "A table inside a document that somebody wrote is that person's words.",
    faults: [
      "/documents | T2 a row without its name",
      "/documents | T2 a table without a caption",
      "/documents/doc-boiler | T2 a row without its name",
      "/documents/doc-boiler | T2 a table without a caption",
    ],
  },
  {
    why: "The privacy and terms texts change only with their next real change of text.",
    faults: [
      "/privacy | W2 \"operator\"",
      "/privacy | W2 \"portal\"",
      "/privacy | W2 \"this app\"",
      "/terms | W2 \"operator\"",
      "catalogue | en privacy.facesText W2 \"operator\"",
      "catalogue | en privacy.heldText W2 \"operator\"",
      "catalogue | en privacy.keepsText W2 \"this app\"",
      "catalogue | en privacy.leavesText W2 \"operator\"",
      "catalogue | en privacy.leavesText W2 \"portal\"",
      "catalogue | en privacy.leavesText W2 \"this app\"",
      "catalogue | en privacy.whoText W2 \"operator\"",
      "catalogue | en terms.p1 W2 \"operator\"",
      "catalogue | en terms.p3 W2 \"operator\"",
      "catalogue | hans privacy.keepsText W2 \"这个网站\"",
      "catalogue | hans privacy.leavesText W2 \"这个网站\"",
      "catalogue | hant privacy.keepsText W2 \"這個網站\"",
      "catalogue | hant privacy.leavesText W2 \"這個網站\"",
    ],
  },
];

/** What only a browser sees, kept by conventions.browser.ts in the same way. */
export const IN_BROWSER: Record<string, string[]> = {};
