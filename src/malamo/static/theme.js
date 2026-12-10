// Apply the saved appearance before the page paints, so it never flashes.
// "light" or "dark" is an explicit choice; anything else follows the system.
try {
  const theme = localStorage.getItem("malamo-theme");
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
    const bar = theme === "dark" ? "#181b1a" : "#f3f2ec";
    for (const meta of document.querySelectorAll('meta[name="theme-color"]')) meta.content = bar;
  }
} catch {
  // Storage can be unavailable; the system preference applies.
}
