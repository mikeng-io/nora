// Runs before anything is drawn, so that whoever chose light or dark never sees the other one first. src/shell/theme.ts keeps the choice.
try {
  const chosen = localStorage.getItem("nora.theme");
  if (chosen === "light" || chosen === "dark") document.documentElement.dataset.theme = chosen;
} catch { /* a device that refuses storage has no choice */ }
