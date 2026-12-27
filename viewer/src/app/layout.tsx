import type { Metadata } from "next";
import localFont from "next/font/local";

import "@/app/globals.css";
import { THEME_SCRIPT } from "@/lib/theme";

/**
 * The local viewer's root layout. It is deliberately self-contained: local
 * font files (no Google/CDN fetch), the shared brand CSS, and no Supabase,
 * no session and no `server-only` import anywhere in the tree.
 *
 * The whole local build is a static export served by the Python engine, so
 * this layout is the only server-rendered file; every page is client-side and
 * reads same-origin JSON under `/api/...`.
 */
const manrope = localFont({
  src: "../fonts/manrope-var.woff2",
  variable: "--font-manrope",
  display: "swap",
});

const jetbrainsMono = localFont({
  src: "../fonts/jetbrains-mono-var.woff2",
  variable: "--font-jetbrains-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Promize ledger viewer",
  description: "The read-only viewer for a Promize ledger installed on this machine.",
  icons: { icon: "/brand/promize-app-icon.svg" },
};

export default function LocalLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${manrope.variable} ${jetbrainsMono.variable}`}>
      <body>
        {/* Resolves the saved theme before first paint: no flash, even on a
            deep link. The browser chrome colour is set here too. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
        {children}
      </body>
    </html>
  );
}
