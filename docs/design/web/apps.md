---
class: design
subject: "an app the installation names, on a page inside the portal"
owns:
  - app page: "the one page of the portal that shows an app the installation names, the same for every app"
area: web
links:
  - {to: docs/design/api/callers.md, rel: uses}
  - {to: docs/design/web/sign-in.md, rel: uses}
---

# Apps in the portal

Every [app](../api/callers.md#apps) the installation names is a place in the menu and is shown on one page, which is the
same for all of them: its name, the app in a frame, and the way to the app's own address. The portal knows no app.
What one is, does and looks like is the app's own, so a new version of it, or another app, changes nothing here.

- **It runs from its own address and reaches nothing of the portal.** It may keep what is its own, use forms, hold the pointer,
  fill the screen and keep it on, play sound, copy or share something and open a link in a new tab. It cannot lead
  the portal anywhere, is lent no microphone, camera or place, and cannot read what was copied.
- **Only a named app comes up there**, and its [sign-in](sign-in.md#inside-an-apps-frame), which runs inside the frame.
- **The app fills what the menu leaves of the window**, on a phone too, and has the keyboard as it opens. Leaving the
  page ends it, and the portal keeps nothing of it.
- **The app, the portal and the issuer stand on one site**, which is one domain of whoever runs Nora. Between two sites a
  browser keeps an app's cookies from it in a frame. A page cannot tell that a frame stayed empty, so the way to
  the app's own address is always there.
