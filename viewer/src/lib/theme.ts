/**
 * Theme preference plumbing, shared by the two viewer shells.
 *
 * The preference is one of `system` (follow the browser), `light`, or `dark`.
 * A tiny inline script resolves it before first paint so the viewer never
 * flashes the wrong theme, even on a deep link. The React control then keeps
 * it in sync across every mounted instance. Nothing here runs on the
 * marketing routes, which stay on the approved light world.
 */
export const THEME_STORAGE_KEY = "promize-theme";

export type ThemePreference = "system" | "light" | "dark";

export const THEME_COLORS = { light: "#ffffff", dark: "#0b0e16" } as const;

/**
 * Runs as the first thing in the viewer's body, before any content paints.
 * Guarded to the viewer's own routes so the marketing site is untouched.
 * Keep it dependency-free and tiny: it is the no-flash guarantee.
 */
export const THEME_SCRIPT = `(function(){try{if(location.pathname.indexOf("/app")!==0)return;var p=localStorage.getItem("${THEME_STORAGE_KEY}");if(p!=="light"&&p!=="dark")p="system";var d=p==="dark"||(p==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);var r=d?"dark":"light";var e=document.documentElement;e.dataset.theme=r;e.dataset.themePref=p;e.style.colorScheme=r;e.style.backgroundColor=d?"${THEME_COLORS.dark}":"${THEME_COLORS.light}";var m=document.querySelector('meta[name="theme-color"]');if(!m){m=document.createElement("meta");m.setAttribute("name","theme-color");document.head.appendChild(m);}m.setAttribute("content",d?"${THEME_COLORS.dark}":"${THEME_COLORS.light}");}catch(_){}})();`;
