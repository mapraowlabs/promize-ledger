"use client";

import { useSyncExternalStore } from "react";
import { Monitor, Moon, Sun, type LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";
import {
  THEME_COLORS,
  THEME_STORAGE_KEY,
  type ThemePreference,
} from "@/lib/theme";

/**
 * One shared store, so the mobile top-bar control and the desktop rail
 * control can never disagree. The inline head script has already applied the
 * resolved theme before paint; this store only keeps the buttons in sync and
 * follows the browser while `system` is chosen.
 */
const listeners = new Set<() => void>();
let preference: ThemePreference | null = null;
let media: MediaQueryList | null = null;

function emit() {
  for (const listener of listeners) listener();
}

function readStored(): ThemePreference {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    return stored === "light" || stored === "dark" ? stored : "system";
  } catch {
    return "system";
  }
}

function resolve(pref: ThemePreference): "light" | "dark" {
  if (pref === "system") {
    return window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }
  return pref;
}

function apply(pref: ThemePreference) {
  const resolved = resolve(pref);
  const root = document.documentElement;
  root.dataset.theme = resolved;
  root.dataset.themePref = pref;
  root.style.colorScheme = resolved;
  root.style.backgroundColor = THEME_COLORS[resolved];
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLORS[resolved]);
}

function init() {
  if (preference !== null) return;
  preference = readStored();
  apply(preference);
  media = window.matchMedia("(prefers-color-scheme: dark)");
  media.addEventListener("change", () => {
    if (preference === "system") {
      apply("system");
      emit();
    }
  });
  emit();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  init();
  return () => listeners.delete(listener);
}

function getSnapshot(): ThemePreference | null {
  return preference;
}

function getServerSnapshot(): ThemePreference | null {
  return null;
}

function setTheme(pref: ThemePreference) {
  preference = pref;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, pref);
  } catch {
    // A blocked storage (private mode) still switches the theme for this tab.
  }
  apply(pref);
  emit();
}

const OPTIONS: { value: ThemePreference; label: string; Icon: LucideIcon }[] = [
  { value: "system", label: "System", Icon: Monitor },
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
];

export function ThemeToggle({ className }: { className?: string }) {
  const active = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);

  return (
    <div
      role="group"
      aria-label="Colour theme"
      className={cn("theme-switch", className)}
    >
      {OPTIONS.map(({ value, label, Icon }) => {
        const isActive = active === value;
        return (
          <button
            key={value}
            type="button"
            aria-label={label}
            aria-pressed={isActive}
            title={label}
            onClick={() => setTheme(value)}
            className={cn("theme-switch-btn", isActive && "is-active")}
          >
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">{label}</span>
          </button>
        );
      })}
    </div>
  );
}
