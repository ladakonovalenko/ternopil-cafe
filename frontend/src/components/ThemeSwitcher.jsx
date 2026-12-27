import { THEMES } from "../theme.js";
import { useLanguage } from "../i18n/LanguageContext.jsx";

// Кольори для прев'ю-кружечків: фон теми + її акцент (діагональ). Це лише
// маленька ілюстрація вибору, тому вони записані тут, а не беруться зі змінних
// — кожен кружечок показує СВОЮ тему, а не поточну.
const PREVIEW = {
  light: ["#F5F6F3", "#2B6C5E"],
  dark: ["#0A100E", "#5EEABE"],
  cappuccino: ["#F6EEE3", "#A8452C"],
};

export default function ThemeSwitcher({ theme, onChange }) {
  const { t } = useLanguage();
  return (
    <div
      role="group"
      aria-label={t("app.themeGroup")}
      className="fixed top-4 right-4 z-40 h-10 px-1.5 rounded-full bg-surface border border-line
                 flex items-center gap-1"
    >
      {THEMES.map((name) => {
        const [bg, accent] = PREVIEW[name];
        const active = name === theme;
        return (
          <button
            key={name}
            type="button"
            onClick={() => onChange(name)}
            aria-label={t(`app.theme.${name}`)}
            aria-pressed={active}
            title={t(`app.theme.${name}`)}
            className={`w-7 h-7 rounded-full border transition-shadow ${
              active ? "ring-2 ring-accent ring-offset-2 ring-offset-surface" : "hover:ring-2 hover:ring-accent/40"
            }`}
            style={{
              background: `linear-gradient(135deg, ${bg} 50%, ${accent} 50%)`,
              borderColor: "rgb(var(--color-line-strong))",
            }}
          />
        );
      })}
    </div>
  );
}
