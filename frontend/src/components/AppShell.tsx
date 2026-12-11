import { Suspense, useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import {
  Activity,
  Clapperboard,
  Cpu,
  Film,
  LayoutDashboard,
  ListChecks,
  Menu,
  PlusCircle,
  Radio,
  Scissors,
  Send,
  Settings2,
  Share2,
  Sparkles,
  X,
} from "lucide-react";
import { cn } from "../lib/format";
import { useHealth } from "../lib/queries";
import { Badge, Spinner } from "./ui";

const navigation = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/new", label: "New project", icon: PlusCircle },
  { to: "/processing", label: "Processing", icon: Activity },
  { to: "/auto-process", label: "Auto process", icon: ListChecks },
  { to: "/live", label: "Clip from live", icon: Radio },
  { to: "/live-clips", label: "Live clips", icon: Clapperboard },
  { to: "/review", label: "Clip studio", icon: Scissors },
  { to: "/editor", label: "Video editor", icon: Settings2 },
  { to: "/exports", label: "Exports", icon: Film },
  { to: "/publishing", label: "Publishing", icon: Send },
  { to: "/settings", label: "Settings", icon: Share2 },
];

const titles: Array<{ match: RegExp; title: string }> = [
  { match: /^\/new/, title: "New project" },
  { match: /^\/processing/, title: "Processing" },
  { match: /^\/auto-process/, title: "Auto process & publish" },
  { match: /^\/live-clips/, title: "Live clips" },
  { match: /^\/live/, title: "Clip from live" },
  { match: /^\/review/, title: "Clip review studio" },
  { match: /^\/editor/, title: "Video editor" },
  { match: /^\/exports/, title: "Exports" },
  { match: /^\/publishing/, title: "Publishing" },
  { match: /^\/settings/, title: "Settings" },
  { match: /^\//, title: "Dashboard" },
];

function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <div className="relative flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 via-violet-600 to-ember-500 shadow-[0_8px_24px_-8px_rgba(139,92,246,0.9)]">
        <Clapperboard className="h-[18px] w-[18px] text-white" strokeWidth={2.4} />
        <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-ember-400 ring-2 ring-ink-950" />
      </div>
      {!compact ? (
        <div className="leading-none">
          <div className="font-display text-[15px] font-semibold tracking-tight text-white">
            ClipForge <span className="text-violet-400">AI</span>
          </div>
          <div className="mt-1 text-[10px] font-medium uppercase tracking-[0.18em] text-zinc-500">Local studio</div>
        </div>
      ) : null}
    </div>
  );
}

function SidebarContent({ onNavigate }: { onNavigate?: () => void }) {
  const health = useHealth();
  const workerRunning = health.data?.worker.running ?? false;
  const currentJob = health.data?.worker.current_job_id;

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center px-5">
        <Logo />
      </div>

      <div className="px-3">
        <div className="mb-2 px-2 text-[10px] font-semibold uppercase tracking-[0.18em] text-zinc-600">Workspace</div>
        <nav className="space-y-1">
          {navigation.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              onClick={onNavigate}
              className={({ isActive }) =>
                cn(
                  "group relative flex items-center gap-3 rounded-xl px-3 py-2.5 text-[13px] font-medium transition",
                  isActive
                    ? "bg-violet-500/[0.12] text-white"
                    : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-100",
                )
              }
            >
              {({ isActive }) => (
                <>
                  {isActive ? (
                    <motion.span
                      layoutId="nav-active"
                      className="absolute inset-y-1.5 left-0 w-0.5 rounded-full bg-violet-400"
                    />
                  ) : null}
                  <item.icon className={cn("h-[17px] w-[17px]", isActive ? "text-violet-300" : "text-zinc-500 group-hover:text-zinc-300")} />
                  {item.label}
                  {item.to === "/new" ? (
                    <span className="ml-auto rounded-md border border-violet-500/25 bg-violet-500/10 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-violet-300">
                      Start
                    </span>
                  ) : null}
                </>
              )}
            </NavLink>
          ))}
        </nav>
      </div>

      <div className="mt-auto p-3">
        <div className="rounded-xl border border-white/[0.07] bg-white/[0.02] p-3.5">
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Local engine</span>
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                health.isError ? "bg-rose-400" : workerRunning ? "bg-emerald-400 animate-pulse-glow" : "bg-amber-400",
              )}
            />
          </div>
          <div className="mt-2.5 space-y-1.5 text-[11px] text-zinc-400">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5">
                <Cpu className="h-3 w-3 text-zinc-600" /> Worker
              </span>
              <span className={workerRunning ? "text-emerald-300" : "text-zinc-500"}>
                {health.isError ? "offline" : workerRunning ? "running" : "idle"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5">
                <Film className="h-3 w-3 text-zinc-600" /> FFmpeg
              </span>
              <span className={health.data?.ffmpeg ? "text-emerald-300" : "text-zinc-500"}>
                {health.data?.ffmpeg ? "ready" : "missing"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5">
                <Sparkles className="h-3 w-3 text-zinc-600" /> AI
              </span>
              <span className="text-zinc-500">local</span>
            </div>
          </div>
          {currentJob ? (
            <div className="mt-2.5 truncate rounded-lg bg-violet-500/10 px-2 py-1.5 font-mono text-[10px] text-violet-300">
              {currentJob}
            </div>
          ) : null}
        </div>
        <div className="mt-3 flex items-center justify-between px-1 text-[10px] text-zinc-600">
          <span>v{health.data?.version ?? "1.0.0"}</span>
          <span>100% on-device</span>
        </div>
      </div>
    </div>
  );
}

export function AppShell() {
  const location = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);
  const health = useHealth();
  const title = titles.find((entry) => entry.match.test(location.pathname))?.title ?? "ClipForge";

  useEffect(() => {
    setMobileOpen(false);
    window.scrollTo({ top: 0, behavior: "instant" as ScrollBehavior });
  }, [location.pathname]);

  return (
    <div className="relative min-h-screen bg-ink-950 text-zinc-200">
      <div className="pointer-events-none fixed inset-0 overflow-hidden" aria-hidden>
        <div className="absolute -left-40 -top-40 h-[520px] w-[520px] rounded-full bg-violet-600/[0.10] blur-[140px]" />
        <div className="absolute -right-32 top-1/3 h-[420px] w-[420px] rounded-full bg-ember-500/[0.05] blur-[130px]" />
        <div className="absolute inset-0 bg-grid-faint bg-[size:56px_56px] opacity-[0.35]" />
        <div className="absolute inset-0 bg-gradient-to-b from-transparent via-ink-950/20 to-ink-950" />
      </div>

      <aside className="fixed inset-y-0 left-0 z-30 hidden w-[248px] border-r border-white/[0.06] bg-ink-900/75 backdrop-blur-xl lg:block">
        <SidebarContent />
      </aside>

      <AnimatePresence>
        {mobileOpen ? (
          <motion.div
            className="fixed inset-0 z-50 lg:hidden"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
          >
            <div className="absolute inset-0 bg-black/70 backdrop-blur-sm" onClick={() => setMobileOpen(false)} />
            <motion.aside
              className="absolute inset-y-0 left-0 w-[272px] border-r border-white/10 bg-ink-900"
              initial={{ x: -300 }}
              animate={{ x: 0 }}
              exit={{ x: -300 }}
              transition={{ type: "spring", stiffness: 340, damping: 34 }}
            >
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                className="absolute right-3 top-4 z-10 rounded-lg p-2 text-zinc-400 hover:bg-white/5 hover:text-white"
                aria-label="Close navigation"
              >
                <X className="h-4 w-4" />
              </button>
              <SidebarContent onNavigate={() => setMobileOpen(false)} />
            </motion.aside>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <div className="relative lg:pl-[248px]">
        <header className="sticky top-0 z-20 border-b border-white/[0.06] bg-ink-950/75 backdrop-blur-xl">
          <div className="flex h-16 items-center justify-between gap-3 px-4 sm:px-6 lg:px-8">
            <div className="flex min-w-0 items-center gap-3">
              <button
                type="button"
                onClick={() => setMobileOpen(true)}
                className="rounded-lg border border-white/10 bg-ink-800/60 p-2 text-zinc-300 lg:hidden"
                aria-label="Open navigation"
              >
                <Menu className="h-4 w-4" />
              </button>
              <div className="min-w-0">
                <div className="truncate font-display text-sm font-semibold text-white">{title}</div>
                <div className="hidden text-[10px] uppercase tracking-[0.16em] text-zinc-600 sm:block">
                  Local-first AI clipping
                </div>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <Badge tone={health.isError ? "rose" : health.data?.status === "ok" ? "emerald" : "amber"} dot>
                <span className="hidden sm:inline">
                  {health.isError ? "Backend offline" : health.data?.status === "ok" ? "Backend online" : "Degraded"}
                </span>
                <span className="sm:hidden">{health.isError ? "Offline" : "Online"}</span>
              </Badge>
              <NavLink
                to="/new"
                className="hidden items-center gap-1.5 rounded-xl border border-violet-400/30 bg-violet-600 px-3.5 py-2 text-xs font-semibold text-white shadow-[0_10px_30px_-14px_rgba(139,92,246,0.9)] transition hover:bg-violet-500 sm:inline-flex"
              >
                <PlusCircle className="h-3.5 w-3.5" />
                New project
              </NavLink>
            </div>
          </div>
        </header>

        <main className="mx-auto w-full max-w-[1500px] px-4 py-6 sm:px-6 sm:py-8 lg:px-8">
          <AnimatePresence mode="wait">
            <motion.div
              key={location.pathname}
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
              transition={{ duration: 0.18 }}
            >
              <Suspense
                fallback={
                  <div className="flex h-[50vh] items-center justify-center">
                    <Spinner className="h-6 w-6" />
                  </div>
                }
              >
                <Outlet />
              </Suspense>
            </motion.div>
          </AnimatePresence>
        </main>
      </div>
    </div>
  );
}
