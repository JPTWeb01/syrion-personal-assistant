import {
  Bot,
  ChartColumn,
  House,
  MessageSquare,
  ScrollText,
  Settings,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

export type NavItem = { href: string; label: string; icon: LucideIcon };

export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/", label: "Home", icon: House },
  { href: "/chat/", label: "Chat", icon: MessageSquare },
  { href: "/agents/", label: "Agents", icon: Bot },
  { href: "/approvals/", label: "Approvals", icon: ShieldCheck },
  { href: "/usage/", label: "Usage", icon: ChartColumn },
  { href: "/audit/", label: "Audit", icon: ScrollText },
  { href: "/settings/", label: "Settings", icon: Settings },
];

export function isActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname === href.replace(/\/$/, "");
}
