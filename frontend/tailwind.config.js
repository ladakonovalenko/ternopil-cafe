/** @type {import('tailwindcss').Config} */
function withOpacity(variableName) {
  return ({ opacityValue }) =>
    opacityValue === undefined
      ? `rgb(var(${variableName}))`
      : `rgb(var(${variableName}) / ${opacityValue})`;
}

export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        bg: withOpacity("--color-bg"),
        surface: withOpacity("--color-surface"),
        ink: withOpacity("--color-ink"),
        "ink-soft": withOpacity("--color-ink-soft"),
        accent: {
          DEFAULT: withOpacity("--color-accent"),
          soft: withOpacity("--color-accent-soft"),
          dark: withOpacity("--color-accent-dark"),
        },
        gold: withOpacity("--color-gold"),
        line: withOpacity("--color-line"),
      },
      fontFamily: {
        // Заголовки й основний текст — Wix Madefor Display, акцентні слова — курсивний Playfair Display
        display: ['"Wix Madefor Display Variable"', "system-ui", "sans-serif"],
        body: ['"Wix Madefor Display Variable"', "system-ui", "sans-serif"],
        accent: ['"Playfair Display Variable"', "Georgia", "serif"],
      },
    },
  },
  plugins: [],
};
