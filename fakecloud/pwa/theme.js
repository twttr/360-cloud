(() => {
  const storageKey = "360-local-theme";
  const preferences = ["system", "light", "dark"];
  const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
  let preference = "system";
  try {
    const saved = localStorage.getItem(storageKey);
    if (preferences.includes(saved)) preference = saved;
  } catch {}

  function apply() {
    const theme = preference === "system" ? (systemTheme.matches ? "dark" : "light") : preference;
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.themePreference = preference;
    document.documentElement.style.colorScheme = theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute(
      "content", theme === "dark" ? "#111713" : "#f4f6f2"
    );
    window.dispatchEvent(new CustomEvent("vacuumthemechange", { detail: { preference, theme } }));
  }

  window.vacuumTheme = {
    get preference() { return preference; },
    get theme() { return document.documentElement.dataset.theme || "light"; },
    cycle() {
      preference = preferences[(preferences.indexOf(preference) + 1) % preferences.length];
      try { localStorage.setItem(storageKey, preference); } catch {}
      apply();
    }
  };
  systemTheme.addEventListener("change", () => {
    if (preference === "system") apply();
  });
  apply();
})();
