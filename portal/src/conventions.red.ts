// What breaks a convention today, under what it waits for. A new fault fails the test, and so does an entry that
// nothing shows any more: take it out with the repair. The list only gets shorter.
export const RED: Record<string, string[]> = {
  "a name for every tool in three languages: a pass still tells a tool by the name the code has": [
    "/panel/audit-log/pass-* | W1 \"message_send\"", "/panel/audit-log/pass-* | W1 \"place_read\"",
    "tools | W1 en a tool shows its code name", "tools | W1 en a tool without a name is not called so", "tools | W1 en a tool without a name shows its code",
    "tools | W1 zh-Hans a tool shows its code name", "tools | W1 zh-Hans a tool without a name shows its code",
    "tools | W1 zh-Hant-HK a tool shows its code name", "tools | W1 zh-Hant-HK a tool without a name shows its code",
  ],
  // A pass is `wake:` and 64 hex in Nora, and a change is counted apart from the passes, so the address says which.
  "a short id from Nora for a pass and a change": ["links | A2 /panel/audit-log/*"],
  // With real ones every room's address would hold `room:`, which needs an address of its own first.
  "an address for a room and a group, after which the sample can have their real ids": ["sample | W3 room and group ids"],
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
