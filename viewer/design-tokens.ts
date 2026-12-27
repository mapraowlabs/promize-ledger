import type { Config } from "tailwindcss";

/**
 * The one source of the Promize brand/design tokens.
 *
 * Brand tokens come from `brand-kit/brand-guide.html` and
 * `site-mockup/DESIGN.md`. The guide wins where the two disagree. Slate family
 * + one ink; green means verified, amber is interface-only. No violet, no
 * yellow, no cream.
 *
 * The semantic shadcn/ui colors (background, foreground, primary, ...) are
 * bound to CSS variables in `src/app/globals.css` so shadcn components inherit
 * the brand. The raw brand tokens below (bg, ink, line, brand, slate, ok,
 * warn, dark) plus the sanctioned type ladder and radial washes are consumed by
 * the viewer's `tailwind.config.ts` and, once promize-cloud is rewired in the
 * split's Step B, by the cloud Tailwind config too. There is no second copy of
 * these values.
 *
 * This module sits at the package root, outside the `./src/**` content globs,
 * so Tailwind never scans it as a source of class names.
 */
export const designTokens: Pick<Config, "darkMode" | "theme"> = {
  darkMode: ["class"],
  theme: {
    container: {
      center: true,
      padding: "1.5rem",
      screens: { "2xl": "1160px" },
    },
    extend: {
      colors: {
        // shadcn/ui semantic colors (CSS variables in globals.css)
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
        // brand tokens, bound to CSS variables in globals.css so the same
        // classes theme the light world and the dark viewer remap.
        bg: {
          DEFAULT: "var(--bg)",
          soft: "var(--bg-soft)",
          tint: "var(--bg-tint)",
        },
        ink: {
          DEFAULT: "var(--ink)",
          soft: "var(--ink-soft)",
          muted: "var(--ink-muted)",
          faint: "var(--ink-faint)",
        },
        line: { DEFAULT: "var(--line)", strong: "var(--line-strong)" },
        brand: { DEFAULT: "var(--brand)", deep: "var(--brand-deep)", soft: "var(--brand-soft)" },
        slate: { mid: "var(--slate-mid)", light: "var(--slate-light)" },
        ok: { DEFAULT: "var(--ok)", soft: "var(--ok-soft)" },
        warn: { DEFAULT: "var(--warn)", light: "rgb(var(--warn-light-rgb) / <alpha-value>)" },
        dark: { DEFAULT: "var(--dark)", soft: "var(--dark-soft)" },
      },
      fontFamily: {
        sans: ["var(--font-manrope)", "system-ui", "sans-serif"],
        mono: ["var(--font-jetbrains-mono)", "ui-monospace", "monospace"],
      },
      // The sanctioned weight ladder from DESIGN.md (200-800 Manrope).
      fontWeight: {
        "450": "450",
        "650": "650",
        "750": "750",
      },
      // The sanctioned type ladder, as shipped in the mockup.
      fontSize: {
        "fs-n1": ["var(--t--1)", { lineHeight: "1.6" }],
        "fs-0": ["var(--t-0)", { lineHeight: "1.6" }],
        "fs-1": ["var(--t-1)", { lineHeight: "1.5" }],
        "fs-2": ["var(--t-2)", { lineHeight: "1.2" }],
        "fs-3": ["var(--t-3)", { lineHeight: "1.12" }],
        "fs-4": ["var(--t-4)", { lineHeight: "1.06" }],
      },
      borderRadius: {
        lg: "var(--radius)",
        md: "calc(var(--radius) - 2px)",
        sm: "calc(var(--radius) - 4px)",
        card: "14px",
        chip: "10px",
      },
      boxShadow: {
        s: "0 1px 2px rgba(11,13,18,.05)",
        m: "0 1px 2px rgba(11,13,18,.05), 0 10px 26px -14px rgba(11,13,18,.22)",
        l: "0 30px 70px -28px rgba(11,13,18,.35), 0 10px 26px -18px rgba(11,13,18,.2)",
      },
      // Radial washes: slate + verified green only. The retired violet is gone.
      backgroundImage: {
        hero: "radial-gradient(60% 55% at 78% 8%, rgba(71,85,105,.22), transparent 62%), radial-gradient(50% 45% at 6% 0%, rgba(11,122,74,.18), transparent 60%)",
        problem:
          "radial-gradient(55% 60% at 100% 0%, rgba(71,85,105,.11), transparent 60%), radial-gradient(45% 50% at 0% 100%, rgba(11,122,74,.09), transparent 60%)",
        how: "radial-gradient(60% 60% at 100% 0%, rgba(71,85,105,.14), transparent 62%), radial-gradient(50% 55% at 0% 100%, rgba(11,122,74,.12), transparent 60%)",
        features:
          "radial-gradient(60% 55% at 0% 0%, rgba(11,122,74,.10), transparent 62%), radial-gradient(55% 60% at 100% 100%, rgba(71,85,105,.12), transparent 60%)",
        who: "radial-gradient(60% 60% at 92% 8%, rgba(71,85,105,.11), transparent 62%), radial-gradient(45% 55% at 0% 100%, rgba(11,122,74,.09), transparent 60%)",
        limits:
          "radial-gradient(65% 70% at 85% -15%, rgba(100,116,139,.30), transparent 60%), radial-gradient(50% 60% at 0% 115%, rgba(11,122,74,.20), transparent 60%)",
        pricing:
          "radial-gradient(60% 60% at 0% 0%, rgba(71,85,105,.13), transparent 62%), radial-gradient(55% 60% at 100% 100%, rgba(11,122,74,.11), transparent 60%)",
        faq: "radial-gradient(55% 55% at 8% 100%, rgba(11,122,74,.10), transparent 60%), radial-gradient(50% 55% at 100% 0%, rgba(71,85,105,.10), transparent 60%)",
        close:
          "radial-gradient(60% 80% at 50% -10%, rgba(100,116,139,.40), transparent 62%), radial-gradient(50% 60% at 8% 115%, rgba(11,122,74,.22), transparent 60%)",
        foot: "radial-gradient(60% 85% at 100% 0%, rgba(100,116,139,.22), transparent 60%), radial-gradient(50% 70% at 0% 100%, rgba(11,122,74,.14), transparent 60%)",
      },
      maxWidth: {
        content: "1160px",
      },
    },
  },
};
