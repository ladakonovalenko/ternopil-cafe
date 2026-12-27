const STORAGE_KEY = "ternopilcafes_theme";

// Три теми. Кожна — це лише набір CSS-змінних у index.css ([data-theme="..."]),
// компоненти про конкретні кольори не знають. Щоб додати четверту тему: додати
// її сюди, блок змінних у index.css і назву в translations.js.
export const THEMES = ["light", "dark", "cappuccino"];

// Теми з темним фоном: для них ще й вмикається клас .dark (світліші червоні
// тексти помилок у index.css). Капучино світла, тому класу .dark не має.
const DARK_THEMES = new Set(["dark"]);

// Колір рядка браузера на телефоні (meta theme-color). Для світлої й темної
// лишається той самий теал, що й був.
const BROWSER_COLOR = { light: "#2B6C5E", dark: "#2B6C5E", cappuccino: "#A8452C" };

export function getInitialTheme() {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (THEMES.includes(stored)) return stored;
  } catch {
    // localStorage може бути недоступний — падаємо на системну тему нижче
  }
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function applyTheme(theme) {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.classList.toggle("dark", DARK_THEMES.has(theme));
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", BROWSER_COLOR[theme] || BROWSER_COLOR.light);
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // тихо ігноруємо — тема просто не запам'ятається між візитами
  }
}
