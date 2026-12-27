import type { Config } from "tailwindcss";

import { designTokens } from "./design-tokens";

/**
 * The local viewer's Tailwind config.
 *
 * The brand/design tokens live once, in `./design-tokens` (shared with the
 * cloud config in the split's Step B). This file only adds the viewer's own
 * content globs and the animation plugin.
 */
const config: Config = {
  ...designTokens,
  content: ["./src/**/*.{ts,tsx}"],
  plugins: [require("tailwindcss-animate")],
};

export default config;
