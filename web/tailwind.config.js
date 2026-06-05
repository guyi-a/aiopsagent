/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: "var(--bg)",
        panel: "var(--panel)",
        "panel-2": "var(--panel-2)",
        "panel-3": "var(--panel-3)",
        border: "var(--line)",
        "border-strong": "var(--line-strong)",
        ink: "var(--text)",
        "ink-2": "var(--text-2)",
        muted: "var(--muted)",
        faint: "var(--faint)",
        accent: { DEFAULT: "var(--accent)", soft: "var(--accent-soft)" },
        "accent-contrast": "var(--accent-contrast)",
        ok: { DEFAULT: "var(--ok)", soft: "var(--ok-soft)" },
        warn: { DEFAULT: "var(--warn)", soft: "var(--warn-soft)" },
        bad: { DEFAULT: "var(--bad)", soft: "var(--bad-soft)" },
      },
      fontFamily: {
        sans: ["Manrope", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["IBM Plex Mono", "ui-monospace", "monospace"],
      },
      letterSpacing: {
        wide2: "0.14em",
      },
    },
  },
  plugins: [],
};
