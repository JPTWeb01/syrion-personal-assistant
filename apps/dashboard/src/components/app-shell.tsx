"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { type PointerEvent, type ReactNode, useEffect, useRef, useState } from "react";

import { StopBanner, StopButton, StopProvider } from "@/components/emergency-stop";
import { PcStatusBanner } from "@/components/pc-status";
import { SessionMenu, SessionProvider } from "@/components/session";
import { SyrionLogo } from "@/components/syrion-logo";
import { ThemeToggle } from "@/components/theme-toggle";
import { useMode } from "@/lib/mode";
import { isActive, navItems } from "@/lib/nav";
import { cn } from "@/lib/utils";

const PIN_KEY = "syrion-sidebar";

/**
 * Responsive shell. From the lg breakpoint: a slim icon rail that opens over the page while the
 * pointer moves on it or keyboard focus is in it, and a pin button that keeps it open (the choice
 * is stored). A pointer that only rests where the rail is, as when a page loads under it, does not
 * open it: an open rail would cover what the pointer then moves to, and stay open over it.
 * Below lg: a tab bar at the bottom. Both render
 * the same items, so navigation is identical on phone, tablet and desktop. On the relay's origin
 * only the pages that work there are listed.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const items = navItems(useMode());
  const [pinned, setPinned] = useState(false);
  const [hovered, setHovered] = useState(false);
  const hoverTimer = useRef<number | undefined>(undefined);
  // Past 12 tabs the phone bar wraps to two rows, so each stays a 24px+ touch target (WCAG 2.5.8)
  // and every tab stays on screen.
  const columns = items.length > 12 ? Math.ceil(items.length / 2) : items.length;

  useEffect(() => {
    // Only the browser knows the stored choice, after hydration.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setPinned(window.localStorage.getItem(PIN_KEY) === "pinned");
  }, []);

  const togglePin = () => {
    const next = !pinned;
    setPinned(next);
    if (next) window.localStorage.setItem(PIN_KEY, "pinned");
    else window.localStorage.removeItem(PIN_KEY);
  };

  useEffect(() => () => window.clearTimeout(hoverTimer.current), []);

  // Only a mouse that really moves opens the rail, after a moment's pause so passing over it
  // on the way to the page does not.
  const onRailPointerMove = (e: PointerEvent) => {
    if (e.pointerType !== "mouse" || hovered || hoverTimer.current !== undefined) return;
    if (e.movementX === 0 && e.movementY === 0) return;
    hoverTimer.current = window.setTimeout(() => {
      hoverTimer.current = undefined;
      setHovered(true);
    }, 75);
  };

  const onRailPointerLeave = () => {
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = undefined;
    setHovered(false);
  };

  // Labels show when the rail is pinned open, hovered or holds focus.
  const reveal =
    pinned || hovered ? "opacity-100" : "opacity-0 group-focus-within/rail:opacity-100";

  return (
    <SessionProvider>
      <StopProvider>
        <div
          className={cn(
            "min-h-dvh transition-[padding] duration-200",
            pinned ? "lg:pl-64" : "lg:pl-[4.5rem]",
          )}
        >
          <a
            href="#main"
            className="sr-only z-50 rounded-md bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
          >
            Skip to content
          </a>

          <aside
            onPointerMove={onRailPointerMove}
            onPointerLeave={onRailPointerLeave}
            className={cn(
              "group/rail fixed inset-y-0 left-0 z-40 hidden flex-col overflow-hidden border-r bg-surface/95 backdrop-blur-xl transition-[width,box-shadow] duration-200 ease-out lg:flex",
              pinned
                ? "w-64"
                : hovered
                  ? "w-64 shadow-[12px_0_40px_-12px_rgb(var(--glow)/0.35)]"
                  : "w-[4.5rem] focus-within:w-64",
            )}
          >
            {/* A thin line of light down the rail's edge. */}
            <span
              aria-hidden="true"
              className="pointer-events-none absolute inset-y-0 right-0 w-px bg-gradient-to-b from-transparent via-primary/50 to-transparent"
            />
            <div className="flex h-16 shrink-0 items-center px-4">
              <Brand labelClassName={cn("transition-opacity duration-200", reveal)} />
            </div>
            <nav
              aria-label="Main"
              className="no-scrollbar flex-1 overflow-x-hidden overflow-y-auto px-3 py-2"
            >
              <ul className="space-y-1">
                {items.map(({ href, label, icon: Icon }) => {
                  const active = isActive(pathname, href);
                  return (
                    <li key={href}>
                      <Link
                        href={href}
                        aria-current={active ? "page" : undefined}
                        className={cn(
                          "relative flex min-h-10 items-center gap-3 rounded-lg px-3 text-sm font-medium whitespace-nowrap transition-colors",
                          active
                            ? "bg-accent text-accent-foreground shadow-[inset_0_0_0_1px_rgb(var(--glow)/0.35),0_0_18px_-8px_rgb(var(--glow)/0.9)]"
                            : "text-muted-foreground hover:bg-muted hover:text-foreground",
                        )}
                      >
                        {active && (
                          <span
                            aria-hidden="true"
                            className="absolute inset-y-2 -left-3 w-1 rounded-r-full bg-primary shadow-[0_0_10px_rgb(var(--glow))]"
                          />
                        )}
                        <Icon className="size-[1.125rem] shrink-0" aria-hidden="true" />
                        <span className={cn("transition-opacity duration-200", reveal)}>
                          {label}
                        </span>
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </nav>
            <div className="shrink-0 border-t p-3">
              <button
                type="button"
                onClick={togglePin}
                aria-pressed={pinned}
                title={pinned ? "Collapse sidebar" : "Keep sidebar open"}
                className="flex min-h-10 w-full items-center gap-3 rounded-lg px-3 text-sm font-medium whitespace-nowrap text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                {pinned ? (
                  <PanelLeftClose className="size-[1.125rem] shrink-0" aria-hidden="true" />
                ) : (
                  <PanelLeftOpen className="size-[1.125rem] shrink-0" aria-hidden="true" />
                )}
                <span className={cn("transition-opacity duration-200", reveal)}>
                  {pinned ? "Collapse sidebar" : "Keep sidebar open"}
                </span>
              </button>
            </div>
          </aside>

          <div className="flex min-h-dvh min-w-0 flex-col">
            <header className="sticky top-0 z-30 flex h-16 items-center justify-between border-b bg-background/75 px-4 backdrop-blur-xl sm:px-6">
              <div className="lg:hidden">
                <Brand />
              </div>
              <div className="ml-auto flex items-center gap-2">
                <StopButton />
                <SessionMenu />
                <ThemeToggle />
              </div>
            </header>
            <PcStatusBanner />
            <StopBanner />

            <main
              id="main"
              tabIndex={-1}
              className={cn(
                "flex-1 px-4 pt-6 outline-none sm:px-6 sm:pt-8 lg:px-10 lg:pb-12",
                columns < items.length ? "pb-36" : "pb-24",
              )}
            >
              <div className="mx-auto w-full max-w-6xl">{children}</div>
            </main>
          </div>

          <nav
            aria-label="Main"
            className="fixed inset-x-0 bottom-0 z-30 border-t bg-surface/90 pb-[env(safe-area-inset-bottom)] shadow-[0_-8px_30px_-12px_rgb(var(--glow)/0.35)] backdrop-blur-xl lg:hidden"
          >
            <ul
              className="grid px-1"
              style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
            >
              {items.map(({ href, label, icon: Icon }) => {
                const active = isActive(pathname, href);
                return (
                  <li key={href}>
                    <Link
                      href={href}
                      aria-current={active ? "page" : undefined}
                      className={cn(
                        "relative flex min-h-14 flex-col items-center justify-center gap-0.5 text-[0.625rem] font-medium tracking-tight transition-colors sm:text-[0.6875rem]",
                        active ? "text-primary" : "text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {/* Divs, so the label stays the link's first span (the tab test reads it). */}
                      {active && (
                        <div
                          aria-hidden="true"
                          className="absolute top-0 left-1/2 h-0.5 w-6 -translate-x-1/2 rounded-full bg-primary shadow-[0_0_10px_rgb(var(--glow))]"
                        />
                      )}
                      <div
                        className={cn(
                          "grid h-7 w-9 place-items-center rounded-full transition-colors sm:w-11",
                          active && "bg-accent shadow-[0_0_14px_-4px_rgb(var(--glow)/0.9)]",
                        )}
                      >
                        <Icon className="size-5" aria-hidden="true" />
                      </div>
                      <span className="max-w-full truncate px-0.5">{label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </nav>
        </div>
      </StopProvider>
    </SessionProvider>
  );
}

function Brand({ labelClassName }: { labelClassName?: string }) {
  return (
    <Link
      href="/"
      className="flex items-center gap-3 rounded-lg text-base font-semibold tracking-tight whitespace-nowrap"
    >
      <SyrionLogo className="size-9 drop-shadow-[0_0_10px_rgb(var(--glow)/0.55)]" />
      <span className={labelClassName}>
        Syrion
        <span className="ml-1.5 align-middle font-mono text-[0.625rem] font-medium tracking-[0.2em] text-muted-foreground uppercase">
          AI
        </span>
      </span>
    </Link>
  );
}
