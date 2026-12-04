"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

import { StopBanner, StopButton, StopProvider } from "@/components/emergency-stop";
import { PcStatusBanner } from "@/components/pc-status";
import { SessionMenu, SessionProvider } from "@/components/session";
import { ThemeToggle } from "@/components/theme-toggle";
import { useMode } from "@/lib/mode";
import { isActive, navItems } from "@/lib/nav";
import { cn } from "@/lib/utils";

/**
 * Responsive shell: a sidebar from the lg breakpoint, a bottom tab bar below it. Both render the
 * same items, so navigation is identical on phone, tablet and desktop. On the relay's origin only
 * the pages that work there are listed.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const items = navItems(useMode());
  // Past 12 tabs the phone bar wraps to two rows, so each stays a 24px+ touch target (WCAG 2.5.8).
  const columns = items.length > 12 ? Math.ceil(items.length / 2) : items.length;

  return (
    <SessionProvider>
      <StopProvider>
        <div className="min-h-dvh lg:grid lg:grid-cols-[15rem_1fr]">
          <a
            href="#main"
            className="sr-only z-50 rounded-md bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
          >
            Skip to content
          </a>

          <aside className="hidden border-r bg-surface lg:flex lg:flex-col">
            <div className="flex h-16 items-center px-5">
              <Brand />
            </div>
            <nav aria-label="Main" className="flex-1 px-3">
              <ul className="space-y-1">
                {items.map(({ href, label, icon: Icon }) => {
                  const active = isActive(pathname, href);
                  return (
                    <li key={href}>
                      <Link
                        href={href}
                        aria-current={active ? "page" : undefined}
                        className={cn(
                          "flex min-h-10 items-center gap-3 rounded-md px-3 text-sm font-medium",
                          active
                            ? "bg-accent text-accent-foreground"
                            : "text-muted-foreground hover:bg-muted hover:text-foreground",
                        )}
                      >
                        <Icon className="size-4" aria-hidden="true" />
                        {label}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </nav>
          </aside>

          <div className="flex min-w-0 flex-col">
            <header className="sticky top-0 z-30 flex h-16 items-center justify-between border-b bg-background/95 px-4 backdrop-blur sm:px-6">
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
                "flex-1 px-4 pt-6 sm:px-6 lg:px-8 lg:pb-10",
                columns < items.length ? "pb-36" : "pb-24",
              )}
            >
              <div className="mx-auto w-full max-w-6xl">{children}</div>
            </main>
          </div>

          <nav
            aria-label="Main"
            className="fixed inset-x-0 bottom-0 z-30 border-t bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden"
          >
            <ul
              className="grid"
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
                        "flex min-h-14 flex-col items-center justify-center gap-1 text-[0.625rem] font-medium tracking-tight sm:text-[0.6875rem]",
                        active ? "text-primary" : "text-muted-foreground hover:text-foreground",
                      )}
                    >
                      <Icon className="size-5" aria-hidden="true" />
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

function Brand() {
  return (
    <Link href="/" className="flex items-center gap-2 text-base font-semibold tracking-tight">
      <span
        aria-hidden="true"
        className="grid size-7 place-items-center rounded-md bg-primary text-sm text-primary-foreground"
      >
        S
      </span>
      Syrion
    </Link>
  );
}
