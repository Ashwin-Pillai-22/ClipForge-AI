import { useMemo } from "react";
import { BarChart3 } from "lucide-react";
import { cn } from "../../lib/format";
import { formatOffset } from "../../lib/live";
import type { LiveChatPoint } from "../../lib/types";

function scoreColor(score: number): string {
  if (score >= 80) return "bg-rose-400";
  if (score >= 60) return "bg-amber-400";
  if (score >= 35) return "bg-violet-400";
  return "bg-sky-500/70";
}

/** Two-second chat buckets from the backend, rendered as a compact histogram. */
export function LiveChatChart({
  series,
  threshold = 65,
  className,
  emptyLabel = "Waiting for chat activity",
}: {
  series: LiveChatPoint[];
  threshold?: number;
  className?: string;
  emptyLabel?: string;
}) {
  const { max, rows } = useMemo(() => {
    const points = series.slice(-90);
    const peak = points.reduce((acc, point) => Math.max(acc, point.messages), 0);
    return { max: Math.max(1, peak), rows: points };
  }, [series]);

  if (!rows.length) {
    return (
      <div
        className={cn(
          "flex h-32 flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-white/10 bg-white/[0.015] text-center",
          className,
        )}
      >
        <BarChart3 className="h-5 w-5 text-zinc-600" />
        <span className="text-xs text-zinc-500">{emptyLabel}</span>
      </div>
    );
  }

  const first = rows[0]?.at ?? 0;
  const last = rows[rows.length - 1]?.at ?? 0;

  return (
    <div className={className}>
      <div className="flex h-32 items-end gap-[2px] rounded-xl border border-white/[0.07] bg-ink-950/60 px-2 pb-2 pt-3">
        {rows.map((point) => {
          const height = Math.max(3, Math.round((point.messages / max) * 100));
          return (
            <div
              key={`${point.at}`}
              className="group relative flex h-full flex-1 items-end"
              title={`${formatOffset(point.at)} · ${point.messages} msgs · score ${point.score.toFixed(0)}`}
            >
              <div
                className={cn(
                  "w-full rounded-t-[2px] transition-[height] duration-300",
                  point.score >= threshold ? scoreColor(point.score) : "bg-violet-500/40 group-hover:bg-violet-400/70",
                )}
                style={{ height: `${height}%` }}
              />
            </div>
          );
        })}
      </div>
      <div className="mt-1.5 flex items-center justify-between text-[10px] text-zinc-600">
        <span>{formatOffset(first)}</span>
        <span>{rows.length} × 2s buckets</span>
        <span>{formatOffset(last)}</span>
      </div>
    </div>
  );
}
