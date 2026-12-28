// What breaks a convention today, under the part of the work that repairs it. A new fault fails the test, and so does
// an entry that nothing shows any more: take it out with the repair. The list only gets shorter.
export const RED: Record<string, string[]> = {
  "part 1: Activity, which becomes the Audit log": [
    "/panel/activity | A5 the heading is not \"Audit log\"", "/panel/activity | A5 the menu does not say \"Audit log\"", "/panel/activity | T2 a heading that is not heard",
    "/panel/activity | T2 a table that is no table", "/panel/activity/pass-* | W1 \"graph_read\"", "catalogue | en did.woken.review W2 \"her regular look back\"",
    "catalogue | en job.reviewing W2 \"her regular look back\"", "catalogue | hans job.reviewing W2 \"定期回顾\"", "catalogue | hant job.reviewing W2 \"定期回顧\"",
    "links | A2 /panel/activity/*", "links | A4 /panel/activity/*?", "routes | A1 /panel/activity", "routes | A5 /panel/activity does not lead to /panel/audit-log",
    "tools | W1 en a tool shows its code name", "tools | W1 en a tool without a name is not called so", "tools | W1 en a tool without a name shows its code",
    "tools | W1 zh-Hans a tool shows its code name", "tools | W1 zh-Hans a tool without a name shows its code", "tools | W1 zh-Hant-HK a tool shows its code name",
    "tools | W1 zh-Hant-HK a tool without a name shows its code",
  ],
  "part 2: one word for how she is": [
    "/panel | T2 a table without a caption", "/panel/health | W2 \"pair\"", "/status | A5 the heading is not \"Health\"", "/status | A5 the menu does not say \"Health\"",
    "/status | W2 \"pair\"", "catalogue | en nav.status W2 is not \"Health\"", "catalogue | en status.means.sign_in W2 \"portal\"",
    "catalogue | en status.reason.signed_out W2 \"pair\"", "catalogue | hans nav.status W2 is not \"运行状况\"", "catalogue | hans status.reason.signed_out W2 \"重新配对\"",
    "catalogue | hant nav.status W2 is not \"運作狀況\"", "catalogue | hant status.reason.signed_out W2 \"重新配對\"", "routes | A5 /status does not lead to /health",
  ],
  "part 3: these checks and the sample": [
    "sample | W3 room and group ids",
  ],
  "part 4: connections and rooms": [
    "/panel/connections | T2 a heading that is not heard", "/panel/connections | T2 a sort button outside a column heading", "/panel/connections | T2 a table that is no table",
    "/panel/rooms | T2 a sort button outside a column heading", "/panel/rooms/new | W1 \"unit\"", "catalogue | en con.do.relink W2 \"link the phone again\"",
    "catalogue | en con.do.relink W2 is not \"Connect again\"", "catalogue | en con.do.sign W2 is not \"Connect again\"", "catalogue | en manage.privatelyNote W2 \"portal\"",
    "catalogue | en manage.privatelyOwn W2 \"portal\"", "catalogue | en manage.shownNote W2 \"portal\"", "catalogue | en manage.sure.shown W2 \"portal\"",
    "catalogue | hans con.do.relink W2 \"重新关联\"", "catalogue | hans con.do.relink W2 is not \"重新连接\"", "catalogue | hans con.do.sign W2 is not \"重新连接\"",
    "catalogue | hans give.look W2 \"这个网站\"", "catalogue | hans manage.privatelyNote W2 \"这个网站\"", "catalogue | hans manage.privatelyOwn W2 \"这个网站\"",
    "catalogue | hans manage.shownNote W2 \"这个网站\"", "catalogue | hans manage.sure.shown W2 \"这个网站\"", "catalogue | hant con.do.relink W2 \"重新連結\"",
    "catalogue | hant con.do.relink W2 is not \"重新連接\"", "catalogue | hant con.do.sign W2 is not \"重新連接\"", "catalogue | hant give.look W2 \"這個網站\"",
    "catalogue | hant manage.link.go W2 \"重新連結\"", "catalogue | hant manage.privatelyNote W2 \"這個網站\"", "catalogue | hant manage.privatelyOwn W2 \"這個網站\"",
    "catalogue | hant manage.shownNote W2 \"這個網站\"", "catalogue | hant manage.sure.shown W2 \"這個網站\"", "catalogue | hant you.may.management.relink W2 \"重新連結\"",
    "links | A2 /panel/connections/*",
  ],
  "part 5: usage and prices": [
    "/panel/usage | T2 a table without a caption", "/panel/usage | axe heading-order", "/panel/usage/hearer%2F2 | T2 a table without a caption",
    "catalogue | hans use.priceNote W2 \"运营者\"", "catalogue | hant use.priceNote W2 \"營運者\"", "links | A1 /panel/usage/*", "links | A2 /panel/usage/*",
  ],
  "part 6: people and behaviour": [
    "/panel/people | T2 a column without its heading", "/panel/people | T2 a table without a caption", "/panel/people/(not there) | A3 the address does not stay",
    "/panel/people/(not there) | T2 a column without its heading", "/panel/people/(not there) | T2 a table without a caption",
    "/panel/people/person-theo | A3 the address does not stay", "/panel/people/person-theo | T2 a column without its heading", "/panel/people/person-theo | T2 a row without its name",
    "/panel/people/person-theo | T2 a table without a caption", "/panel/people/person-theo | W2 \"portal\"", "/panel/people/person-theo | axe heading-order",
    "catalogue | en manage.nora.job.remembering W2 is not \"Reflection\"", "catalogue | hans manage.nora.job.remembering W2 is not \"反思\"",
    "catalogue | hant manage.nora.job.remembering W2 is not \"反思\"", "links | A2 /panel/behaviour/*", "links | A4 /panel/people?who=",
  ],
  "part 7: pages for everybody, without Files": [
    "/api | S7 more than one h1", "/api | S7 more than one main", "/api | W2 \"portal\"", "/api | axe heading-order", "/api | axe landmark-main-is-top-level",
    "/api | axe landmark-no-duplicate-main", "/api | axe landmark-unique", "/api | axe select-name", "/approve | S7 no main", "/approve | axe region",
    "/documents | S7 more than one h1", "/documents/(not there) | S7 no h1",
    "/documents/doc-boiler | S7 no h1", "/people/(not there) | S7 no h1",
    "/people/person-theo | S7 no h1", "/rooms/(not there) | S7 no h1",
    "/rooms/room-hikers | S7 no h1", "/settings | W2 \"on status\"", "/settings | W2 \"portal\"", "/sign-in/issuer/login | S7 no h1",
    "/threads/(not there) | S7 no h1", "/threads/thread-dinner | S7 no h1", "catalogue | en api.lede W2 \"portal\"", "catalogue | en platform.portal W2 \"portal\"", "catalogue | en sample.managesNote W2 \"on status\"", "catalogue | en settings.languageNote W2 \"portal\"",
    "catalogue | en settings.lede W2 \"portal\"", "catalogue | en talk.voiceDenied W2 \"portal\"", "catalogue | en talk.where W2 \"portal\"", "catalogue | en who.away W2 \"portal\"", "catalogue | hans api.lede W2 \"这个网站\"", "catalogue | hans platform.portal W2 \"这个网站\"", "catalogue | hans sample.managesNote W2 \"“状态”\"",
    "catalogue | hans settings.languageNote W2 \"这个网站\"", "catalogue | hans settings.lede W2 \"这个网站\"", "catalogue | hans settings.notifyRefused W2 \"这个网站\"",
    "catalogue | hans talk.where W2 \"这个网站\"", "catalogue | hant api.lede W2 \"這個網站\"", "catalogue | hant platform.portal W2 \"這個網站\"", "catalogue | hant sample.managesNote W2 \"「狀態」\"",
    "catalogue | hant settings.languageNote W2 \"這個網站\"", "catalogue | hant settings.lede W2 \"這個網站\"", "catalogue | hant settings.notifyRefused W2 \"這個網站\"",
    "catalogue | hant talk.where W2 \"這個網站\"", "conversation | W2 \"portal\"",
  ],
  "no part yet": [
    "/artifacts/file-trail | S7 no h1", "/files/(not there) | S7 no h1", "/files/came-0 | S7 no h1", "/panel/instance | A5 the heading is not \"This Nora\"",
    "/panel/instance | A5 the menu does not say \"This Nora\"", "/panel/instance | W1 \"instance\"", "catalogue | en back W2 \"portal\"",
    "catalogue | en page.instance W1 \"instance\"", "catalogue | en page.instance W2 is not \"This Nora\"", "catalogue | hans back W2 \"主页\"", "catalogue | hant back W2 \"主頁\"",
    "conversation | axe heading-order", "links | A2 /panel/set-up/*", "panel menu | W1 \"instance\"", "panel menu | W2 \"portal\"", "panel menu | axe region",
    "routes | A1 /artifacts/$id", "routes | A5 /artifacts/file-trail does not lead to /files/file-trail",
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
export const IN_BROWSER: Record<string, string[]> = {
  "part 6: people and behaviour": [
    "/panel/behaviour | axe color-contrast #af5321 on #ede9e1 (light)", "/panel/behaviour/llm.reasoning_effort | axe color-contrast #af5321 on #ede9e1 (light)",
  ],
  "part 7: pages for everybody, without Files": [
    "/music | axe label-content-name-mismatch", "conversation | axe label-content-name-mismatch",
  ],
  "no part yet": [
    "panel menu | axe label-content-name-mismatch",
  ],
};
