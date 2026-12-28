// Shows the shape of the page at once to whoever was last here, while the app is still on its way; src/shell/opening.tsx takes it away.
// It stands in index.html and says nothing of anybody. The map and the graph fill the page, so only the menu is drawn there.
try {
  const who = localStorage.getItem("nora/last"), of = document.documentElement.dataset;
  if (who && !/^\/(sign-in|set-up|approve|privacy|terms|self-service)(\/|$)/.test(location.pathname)) {
    const talk = localStorage.getItem(`nora/${who}/talk`), map = /^\/(circle|graph)(\/|$)/.test(location.pathname);
    of.opening = map ? "map" : "list";
    // An app that never comes is not waited for. One that is here takes the shape away itself.
    setTimeout(() => { if (!document.getElementById("root")?.firstChild) delete of.opening; }, 20_000);
    // As src/conversation/state.ts decides it: the conversation beside the page takes some of its width.
    if (!map && matchMedia("(min-width: 1100px)").matches && (talk ? talk === "open" : matchMedia("(min-width: 1440px)").matches)) of.dock = "";
  }
} catch { /* a device that refuses storage waits for the app */ }
