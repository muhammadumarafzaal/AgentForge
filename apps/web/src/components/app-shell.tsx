"use client";

import {
  Activity,
  Bot,
  BookOpen,
  Check,
  ChevronsUpDown,
  CreditCard,
  FlaskConical,
  FolderKanban,
  LayoutDashboard,
  ListTree,
  LogOut,
  Menu,
  Moon,
  Plug,
  Rocket,
  Server,
  Settings,
  ShieldCheck,
  Sun,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTheme } from "next-themes";
import { useState, type ReactNode } from "react";

import { Logo } from "@/components/logo";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { UsageNotice } from "@/components/usage/usage-notice";
import { useSession } from "@/lib/session";
import { useApprovals } from "@/lib/workflow-queries";
import { cn } from "cn";

type NavItem = { href: string; label: string; icon: LucideIcon };

const NAV: NavItem[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard },
  { href: "/projects", label: "Projects", icon: FolderKanban },
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/workflows", label: "Workflow Studio", icon: Workflow },
  { href: "/runs", label: "Runs", icon: Activity },
  { href: "/observability", label: "Observability", icon: ListTree },
  { href: "/approvals", label: "Approvals", icon: ShieldCheck },
  { href: "/deployments", label: "Deployments", icon: Rocket },
  { href: "/knowledge", label: "Knowledge Hub", icon: BookOpen },
  { href: "/mcp", label: "MCP Registry", icon: Server },
  { href: "/integrations", label: "Integrations", icon: Plug },
  { href: "/usage", label: "Usage and Billing", icon: CreditCard },
  { href: "/settings", label: "Settings", icon: Settings },
];

const PLANNED: Omit<NavItem, "href">[] = [
  { label: "Evaluation Lab", icon: FlaskConical },
];

function PendingCount() {
  const total = useApprovals({ status: "pending", limit: 1 }, { interval: 30_000 }).data?.total;
  if (!total) return null;
  return (
    <span className="ml-auto rounded-full bg-warning/15 px-1.5 text-xs font-medium text-warning tabular-nums">
      {total}
      <span className="sr-only"> waiting</span>
    </span>
  );
}

function Navigation({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="flex-1 overflow-y-auto px-2 py-3">
      <ul className="space-y-0.5">
        {NAV.map(({ href, label, icon: Icon }) => {
          const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
          return (
            <li key={href}>
              <Link
                href={href}
                onClick={onNavigate}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex h-8 items-center gap-2.5 rounded-md px-2.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  active
                    ? "bg-accent font-medium text-foreground [&>svg]:text-primary"
                    : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                <Icon className="size-4" aria-hidden />
                {label}
                {href === "/approvals" && <PendingCount />}
              </Link>
            </li>
          );
        })}
      </ul>
      <h2 className="mt-6 mb-1.5 px-2.5 text-xs font-medium text-muted-foreground">
        Not available yet
      </h2>
      <ul className="space-y-0.5">
        {PLANNED.map(({ label, icon: Icon }) => (
          <li
            key={label}
            className="flex h-8 items-center gap-2.5 px-2.5 text-sm text-muted-foreground/70"
          >
            <Icon className="size-4" aria-hidden />
            {label}
          </li>
        ))}
      </ul>
    </nav>
  );
}

function OrganizationMenu() {
  const { memberships, organization, switchOrganization } = useSession();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button variant="ghost" className="w-full justify-between px-2" aria-label="Organization" />
        }
      >
        <span className="truncate">{organization.organization_name}</span>
        <ChevronsUpDown className="text-muted-foreground" aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        <DropdownMenuGroup>
          <DropdownMenuLabel>Organizations</DropdownMenuLabel>
          {memberships.map((m) => (
            <DropdownMenuItem
              key={m.organization_id}
              onClick={() => switchOrganization(m.organization_id)}
            >
              <span className="truncate">{m.organization_name}</span>
              {m.organization_id === organization.organization_id && (
                <Check className="ml-auto" aria-label="Selected" />
              )}
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function UserMenu() {
  const { user, organization, signOut } = useSession();
  const { resolvedTheme, setTheme } = useTheme();
  const dark = resolvedTheme === "dark";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button variant="ghost" className="h-11 w-full justify-start px-2" aria-label="Account" />
        }
      >
        <span
          aria-hidden
          className="grid size-7 shrink-0 place-items-center rounded-full bg-secondary text-xs font-medium"
        >
          {user.name.slice(0, 1).toUpperCase()}
        </span>
        <span className="min-w-0 text-left">
          <span className="block truncate text-sm">{user.name}</span>
          <span className="block text-xs text-muted-foreground capitalize">
            {organization.role}
          </span>
        </span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" className="w-56">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="truncate">{user.email}</DropdownMenuLabel>
          <DropdownMenuItem onClick={() => setTheme(dark ? "light" : "dark")}>
            {dark ? <Sun aria-hidden /> : <Moon aria-hidden />}
            {dark ? "Light theme" : "Dark theme"}
          </DropdownMenuItem>
          <DropdownMenuItem onClick={() => void signOut()}>
            <LogOut aria-hidden /> Sign out
          </DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="flex min-h-screen">
      <a
        href="#content"
        className="sr-only z-50 rounded-md bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>
      {open && (
        <div
          className="fixed inset-0 z-30 bg-black/50 md:hidden"
          onClick={() => setOpen(false)}
          aria-hidden
        />
      )}
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex w-60 flex-col border-r bg-sidebar transition-transform md:visible md:translate-x-0",
          open ? "translate-x-0" : "invisible -translate-x-full",
        )}
      >
        <div className="flex h-14 items-center px-4">
          <Logo />
        </div>
        <div className="border-b px-2 pb-2">
          <OrganizationMenu />
        </div>
        <Navigation onNavigate={() => setOpen(false)} />
        <div className="border-t p-2">
          <UserMenu />
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col md:pl-60">
        <div className="flex h-14 items-center gap-2 border-b px-4 md:hidden">
          <Button
            variant="ghost"
            size="icon"
            aria-label="Open navigation"
            aria-expanded={open}
            onClick={() => setOpen(true)}
          >
            <Menu />
          </Button>
          <Logo />
        </div>
        <UsageNotice />
        <main id="content" className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 md:px-8 md:py-8">
          {children}
        </main>
      </div>
    </div>
  );
}
