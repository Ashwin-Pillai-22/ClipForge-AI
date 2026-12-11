import type { MomentDecision, ScoreBreakdown as Scores } from "../lib/types";
import { SCORE_DIMENSIONS } from "../lib/status";
import { cn, formatScore } from "../lib/format";

const barTone = (value: number) => {
  if (value >= 78) return "from-violet-600 to-violet-400";
  if (value >= 62) return "from-emerald-600 to-emerald-400";
  if (value >= 45) return "from-amber-500 to-amber-300";
  return "from-rose-600 to-rose-400";
};

const decisionTone = (recommendation?: string) => {
  if (recommendation === "reject") return "text-rose-300 border-rose-400/30 bg-rose-400/10";
  if (recommendation === "review") return "text-amber-300 border-amber-400/30 bg-amber-400/10";
  return "text-emerald-300 border-emerald-400/30 bg-emerald-400/10";
};

export function ScoreBreakdown({
  scores,
  composite,
  compact = false,
  showWeights = true,
  decision = null,
}: {
  scores: Partial<Scores> & Record<string, unknown>;
  composite: number;
  compact?: boolean;
  showWeights?: boolean;
  decision?: MomentDecision | null;
}) {
  const reasons = decision?.rejection_reasons ?? [];
  const signals = decision?.signals ?? {};
  const adjustments = decision?.score_adjustments ?? {};

  return (
    <div className="space-y-3">
      <div className="flex items-end justify-between gap-3">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Composite score</div>
          <div className="mt-0.5 font-display text-2xl font-semibold text-white">
            {formatScore(composite)}
            <span className="ml-1 text-xs font-normal text-zinc-500">/ 100</span>
          </div>
        </div>
        {showWeights ? (
          <div className="text-right text-[10px] leading-relaxed text-zinc-600">
            Weighted editorial estimate
            <br />
            LLM dimensions → ranker composite
          </div>
        ) : null}
      </div>

      <div className={cn("space-y-2.5", compact && "space-y-2")}>
        {SCORE_DIMENSIONS.map((dimension) => {
          const raw = scores[dimension.key];
          const value = typeof raw === "number" && Number.isFinite(raw) ? Math.max(0, Math.min(100, raw)) : 0;
          const adjustment = adjustments[dimension.key];
          return (
            <div key={dimension.key}>
              <div className="mb-1 flex items-center justify-between gap-2 text-[11px]">
                <span className="flex min-w-0 items-center gap-1.5 text-zinc-400" title={dimension.description}>
                  <span className="truncate">{dimension.label}</span>
                  {showWeights ? (
                    <span className="shrink-0 rounded bg-white/[0.05] px-1 py-0.5 font-mono text-[9px] text-zinc-500">
                      {dimension.weight}%
                    </span>
                  ) : null}
                  {typeof adjustment === "number" && adjustment !== 0 ? (
                    <span
                      className={cn(
                        "shrink-0 rounded px-1 py-0.5 font-mono text-[9px]",
                        adjustment > 0 ? "bg-emerald-400/10 text-emerald-300" : "bg-rose-400/10 text-rose-300",
                      )}
                      title="Deterministic review adjustment"
                    >
                      {adjustment > 0 ? "+" : ""}
                      {adjustment.toFixed(1)}
                    </span>
                  ) : null}
                </span>
                <span className="shrink-0 font-mono text-zinc-300">{value.toFixed(0)}</span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-white/[0.06]">
                <div
                  className={cn("h-full rounded-full bg-gradient-to-r transition-all duration-500", barTone(value))}
                  style={{ width: `${value}%` }}
                />
              </div>
            </div>
          );
        })}
      </div>

      {decision && !compact ? (
        <div className="space-y-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className={cn("rounded border px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider", decisionTone(decision.recommendation))}>
              {decision.recommendation ?? "keep"}
            </span>
            {typeof decision.confidence === "number" ? (
              <span className="text-[10px] text-zinc-500">review confidence {(decision.confidence * 100).toFixed(0)}%</span>
            ) : null}
            {typeof decision.penalty === "number" && decision.penalty > 0 ? (
              <span className="text-[10px] text-rose-300/80">penalty −{decision.penalty.toFixed(1)}</span>
            ) : null}
          </div>
          {decision.summary ? <p className="text-[10px] leading-relaxed text-zinc-400">{decision.summary}</p> : null}
          {reasons.length ? (
            <div className="flex flex-wrap gap-1">
              {reasons.map((reason) => (
                <span key={reason} className="rounded bg-rose-400/10 px-1.5 py-0.5 text-[9px] text-rose-300">
                  {reason.replaceAll("_", " ")}
                </span>
              ))}
            </div>
          ) : null}
          <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[10px] text-zinc-500 sm:grid-cols-4">
            {Object.entries(signals)
              .filter(([key]) => key !== "overall" && key !== "measured_overall")
              .map(([key, value]) => (
                <span key={key}>
                  {key}: <span className="font-mono text-zinc-300">{value.toFixed(0)}</span>
                </span>
              ))}
          </div>
        </div>
      ) : null}

      {!compact ? (
        <p className="text-[10px] leading-relaxed text-zinc-600">
          Hook 25 · Emotion 20 · Standalone 20 · Value 15 · Story 10 · Pacing 10. The model proposes
          dimension scores; ClipForge blends measured signals, clamps them, computes the composite, then snaps
          boundaries to transcript words. Review flags explain why a candidate was kept or rejected.
        </p>
      ) : null}
    </div>
  );
}
