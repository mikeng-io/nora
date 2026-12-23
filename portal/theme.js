// Runs before anything is drawn, so that whoever chose light or dark, or which dark, never sees another one first. src/shell/theme.ts keeps the choice.
try {
  const chosen = localStorage.getItem("nora.theme");
  if (chosen === "light" || chosen === "dark") document.documentElement.dataset.theme = chosen;
  if (localStorage.getItem("nora.night") === "navy") document.documentElement.dataset.night = "navy";
} catch { /* a device that refuses storage has no choice */ }
