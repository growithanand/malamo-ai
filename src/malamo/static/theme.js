// Apply the saved theme before the page paints, so it never flashes.
try {
  const theme = localStorage.getItem("malamo-theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // Storage can be unavailable; the system preference applies.
}
