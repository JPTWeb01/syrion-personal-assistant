import {
  Bot,
  BriefcaseBusiness,
  CalendarDays,
  ClipboardList,
  ChartColumn,
  Code,
  Globe,
  GraduationCap,
  House,
  ListTodo,
  Mail,
  MessageSquare,
  NotebookText,
  Receipt,
  ScrollText,
  Search,
  Settings,
  TrendingUp,
  Wallet,
  Zap,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

/** `remote`: also on the relay's origin, where only these work (ADR-0026). */
export type NavItem = { href: string; label: string; icon: LucideIcon; remote?: boolean };

export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/", label: "Home", icon: House, remote: true },
  { href: "/chat/", label: "Chat", icon: MessageSquare, remote: true },
  { href: "/notes/", label: "Notes", icon: NotebookText },
  { href: "/mail/", label: "Mail", icon: Mail },
  { href: "/receipts/", label: "Receipts", icon: Receipt, remote: true },
  { href: "/expenses/", label: "Expenses", icon: Wallet, remote: true },
  { href: "/calendar/", label: "Calendar", icon: CalendarDays, remote: true },
  { href: "/jobs/", label: "Jobs", icon: BriefcaseBusiness, remote: true },
  { href: "/applications/", label: "Applications", icon: ClipboardList },
  { href: "/tasks/", label: "Tasks", icon: ListTodo },
  { href: "/research/", label: "Research", icon: Search },
  { href: "/insights/", label: "Insights", icon: TrendingUp },
  { href: "/learning/", label: "Learning", icon: GraduationCap },
  { href: "/agents/", label: "Agents", icon: Bot },
  { href: "/developer/", label: "Developer", icon: Code },
  { href: "/websites/", label: "Websites", icon: Globe },
  { href: "/macros/", label: "Macro settings", icon: Zap },
  { href: "/approvals/", label: "Approvals", icon: ShieldCheck, remote: true },
  { href: "/usage/", label: "Usage", icon: ChartColumn },
  { href: "/audit/", label: "Audit", icon: ScrollText },
  { href: "/settings/", label: "Settings", icon: Settings, remote: true },
];

export function navItems(mode: "local" | "remote" | null): readonly NavItem[] {
  return mode === "remote" ? NAV_ITEMS.filter((item) => item.remote) : NAV_ITEMS;
}

export function isActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname === href.replace(/\/$/, "");
}
