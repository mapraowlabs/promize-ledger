"use client";

import { useEffect, useState } from "react";

/**
 * A tiny pathname store for the local single-page viewer.
 *
 * The engine serves the built `index.html` for every extensionless `/app/...`
 * route (the SPA fallback), so the bundle owns routing. Internal links are
 * plain anchors; one delegated click handler turns a same-origin `/`-prefixed
 * link into a `pushState` instead of a full reload, and `popstate` covers Back.
 */
const NAVIGATE_EVENT = "promize:navigate";

function readPath(): string {
  if (typeof window === "undefined") return "/app";
  return window.location.pathname;
}

export function usePathname(): string {
  const [path, setPath] = useState("/app");

  useEffect(() => {
    const sync = () => setPath(readPath());
    sync();
    window.addEventListener("popstate", sync);
    window.addEventListener(NAVIGATE_EVENT, sync);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener(NAVIGATE_EVENT, sync);
    };
  }, []);

  return path;
}

export function navigate(href: string) {
  if (typeof window === "undefined") return;
  window.history.pushState(null, "", href);
  window.dispatchEvent(new Event(NAVIGATE_EVENT));
}

/** Intercept same-origin internal links so they pushState instead of reload. */
export function useInternalLinks() {
  useEffect(() => {
    function onClick(event: MouseEvent) {
      if (event.defaultPrevented) return;
      if (event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      const anchor = target?.closest("a");
      if (!anchor) return;
      const href = anchor.getAttribute("href");
      if (!href || !href.startsWith("/")) return;
      if (anchor.target && anchor.target !== "_self") return;
      if (anchor.hasAttribute("download")) return;
      event.preventDefault();
      navigate(href);
      window.scrollTo(0, 0);
    }
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);
}
