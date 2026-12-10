import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";

export function PageHeader({
  title,
  description,
  demo = false,
  actions,
}: {
  title: string;
  description: string;
  demo?: boolean;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-6 flex flex-col gap-3 sm:mb-8 sm:flex-row sm:items-start sm:justify-between">
      <div className="space-y-2">
        <div
          aria-hidden="true"
          className="h-0.5 w-10 rounded-full bg-primary shadow-[0_0_12px_rgb(var(--glow)/0.9)]"
        />
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">{title}</h1>
          {demo && <Badge tone="warning">Demo data</Badge>}
        </div>
        <p className="max-w-prose text-sm text-muted-foreground">{description}</p>
      </div>
      {actions}
    </div>
  );
}
