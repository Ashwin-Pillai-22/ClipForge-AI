import type { ReactNode } from "react";
import { cn } from "../lib/format";
import { Card } from "./ui";

export function StatCard({
  icon,
  label,
  value,
  hint,
  accent = "violet",
}: {
  icon: ReactNode;
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  accent?: "violet" | "emerald" | "amber" | "rose" | "sky";
}) {
  const accents = {
    violet: "border-violet-500/20 bg-violet-500/[0.08] text-violet-300",
    emerald: "border-emerald-500/20 bg-emerald-500/[0.08] text-emerald-300",
    amber: "border-amber-500/20 bg-amber-500/[0.08] text-amber-300",
    rose: "border-rose-500/20 bg-rose-500/[0.08] text-rose-300",
    sky: "border-sky-500/20 bg-sky-500/[0.08] text-sky-300",
  };
  return (
    <Card className="p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">{label}</div>
          <div className="mt-1.5 font-display text-2xl font-semibold tracking-tight text-white">{value}</div>
          {hint ? <div className="mt-1 text-[11px] leading-relaxed text-zinc-500">{hint}</div> : null}
        </div>
        <div className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border", accents[accent])}>
          {icon}
        </div>
      </div>
    </Card>
  );
}
