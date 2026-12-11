import {
  forwardRef,
  useEffect,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { AlertTriangle, CheckCircle2, Info, Loader2, X } from "lucide-react";
import { AnimatePresence, motion } from "framer-motion";
import { cn } from "../lib/format";
import type { Tone } from "../lib/status";

/* -------------------------------------------------------------------------- */
/* Buttons                                                                     */
/* -------------------------------------------------------------------------- */

type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "outline" | "success";
type ButtonSize = "sm" | "md" | "lg";

const buttonVariants: Record<ButtonVariant, string> = {
  primary:
    "bg-violet-600 text-white shadow-[0_10px_30px_-12px_rgba(139,92,246,0.9)] hover:bg-violet-500 active:bg-violet-700 border border-violet-400/30",
  secondary:
    "bg-ink-700/80 text-zinc-100 border border-white/10 hover:bg-ink-600 hover:border-white/20",
  ghost: "bg-transparent text-zinc-300 hover:bg-white/5 hover:text-white border border-transparent",
  danger:
    "bg-ember-500/10 text-ember-400 border border-ember-500/30 hover:bg-ember-500/20 hover:text-ember-300",
  outline:
    "bg-transparent text-violet-300 border border-violet-500/40 hover:bg-violet-500/10 hover:border-violet-400/60",
  success:
    "bg-emerald-500/10 text-emerald-300 border border-emerald-500/30 hover:bg-emerald-500/20",
};

const buttonSizes: Record<ButtonSize, string> = {
  sm: "h-8 px-3 text-xs gap-1.5 rounded-lg",
  md: "h-10 px-4 text-sm gap-2 rounded-xl",
  lg: "h-12 px-6 text-sm gap-2.5 rounded-xl",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  icon?: ReactNode;
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { className, variant = "secondary", size = "md", loading = false, icon, children, disabled, ...props },
  ref,
) {
  return (
    <button
      ref={ref}
      disabled={disabled || loading}
      className={cn(
        "inline-flex select-none items-center justify-center font-medium transition-all duration-150",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet-400/70 focus-visible:ring-offset-2 focus-visible:ring-offset-ink-900",
        "disabled:cursor-not-allowed disabled:opacity-45",
        buttonVariants[variant],
        buttonSizes[size],
        className,
      )}
      {...props}
    >
      {loading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : icon}
      {children}
    </button>
  );
});

export function IconButton({
  label,
  className,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { label: string }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      className={cn(
        "inline-flex h-9 w-9 items-center justify-center rounded-lg border border-white/10 bg-ink-800/70 text-zinc-400",
        "transition hover:border-white/20 hover:bg-ink-700 hover:text-white",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet-400/70",
        "disabled:cursor-not-allowed disabled:opacity-40",
        className,
      )}
      {...props}
    >
      {children}
    </button>
  );
}

/* -------------------------------------------------------------------------- */
/* Surfaces                                                                    */
/* -------------------------------------------------------------------------- */

export function Card({
  className,
  children,
  hover = false,
  ...props
}: React.HTMLAttributes<HTMLDivElement> & { hover?: boolean }) {
  return (
    <div
      className={cn(
        "rounded-2xl border border-white/[0.07] bg-ink-850/80 shadow-card backdrop-blur-sm",
        hover && "transition duration-200 hover:-translate-y-0.5 hover:border-violet-500/30 hover:bg-ink-800/90",
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}

export function SectionHeader({
  title,
  description,
  actions,
  eyebrow,
  className,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  eyebrow?: string;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-wrap items-end justify-between gap-4", className)}>
      <div className="min-w-0">
        {eyebrow ? (
          <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-[0.18em] text-violet-400">{eyebrow}</div>
        ) : null}
        <h2 className="font-display text-lg font-semibold tracking-tight text-white sm:text-xl">{title}</h2>
        {description ? <p className="mt-1 max-w-2xl text-sm leading-relaxed text-zinc-400">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}

export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
  children,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  eyebrow?: string;
  children?: ReactNode;
}) {
  return (
    <div className="mb-7">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          {eyebrow ? (
            <div className="mb-2 inline-flex items-center gap-2 rounded-full border border-violet-500/20 bg-violet-500/[0.07] px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.16em] text-violet-300">
              {eyebrow}
            </div>
          ) : null}
          <h1 className="font-display text-2xl font-semibold tracking-tight text-white sm:text-3xl">{title}</h1>
          {description ? <p className="mt-2 max-w-3xl text-sm leading-relaxed text-zinc-400">{description}</p> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      {children ? <div className="mt-5">{children}</div> : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Badges & tones                                                              */
/* -------------------------------------------------------------------------- */

export const toneClasses: Record<Tone, string> = {
  violet: "border-violet-500/30 bg-violet-500/10 text-violet-300",
  emerald: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  amber: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  rose: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  sky: "border-sky-500/30 bg-sky-500/10 text-sky-300",
  slate: "border-white/10 bg-white/[0.04] text-zinc-400",
};

export function Badge({
  tone = "slate",
  children,
  className,
  dot = false,
}: {
  tone?: Tone;
  children: ReactNode;
  className?: string;
  dot?: boolean;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold leading-none",
        toneClasses[tone],
        className,
      )}
    >
      {dot ? <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden /> : null}
      {children}
    </span>
  );
}

/* -------------------------------------------------------------------------- */
/* Progress                                                                    */
/* -------------------------------------------------------------------------- */

export function ProgressBar({
  value,
  tone = "violet",
  className,
  height = "h-2",
  indeterminate = false,
}: {
  value: number;
  tone?: Tone;
  className?: string;
  height?: string;
  indeterminate?: boolean;
}) {
  const toneBar: Record<Tone, string> = {
    violet: "bg-gradient-to-r from-violet-600 to-violet-400",
    emerald: "bg-gradient-to-r from-emerald-600 to-emerald-400",
    amber: "bg-gradient-to-r from-amber-500 to-amber-300",
    rose: "bg-gradient-to-r from-rose-600 to-rose-400",
    sky: "bg-gradient-to-r from-sky-600 to-sky-400",
    slate: "bg-zinc-500",
  };
  const safe = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
  return (
    <div
      className={cn("relative w-full overflow-hidden rounded-full bg-white/[0.07]", height, className)}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={indeterminate ? undefined : Math.round(safe)}
    >
      {indeterminate ? (
        <div className={cn("absolute inset-y-0 w-1/3 animate-shimmer rounded-full", toneBar[tone])} />
      ) : (
        <motion.div
          className={cn("h-full rounded-full transition-[width] duration-500 ease-out", toneBar[tone])}
          initial={false}
          animate={{ width: `${safe}%` }}
        />
      )}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Forms                                                                       */
/* -------------------------------------------------------------------------- */

export function Field({
  label,
  hint,
  error,
  children,
  className,
  htmlFor,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
  className?: string;
  htmlFor?: string;
}) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <label htmlFor={htmlFor} className="block text-xs font-medium text-zinc-300">
        {label}
      </label>
      {children}
      {error ? <p className="text-xs text-ember-400">{error}</p> : hint ? <p className="text-xs leading-relaxed text-zinc-500">{hint}</p> : null}
    </div>
  );
}

const inputClasses =
  "w-full rounded-xl border border-white/10 bg-ink-900/80 px-3.5 py-2.5 text-sm text-white placeholder:text-zinc-600 " +
  "transition focus:border-violet-500/60 focus:bg-ink-900 focus:outline-none focus:ring-2 focus:ring-violet-500/20 " +
  "disabled:cursor-not-allowed disabled:opacity-50";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input(
  { className, ...props },
  ref,
) {
  return <input ref={ref} className={cn(inputClasses, className)} {...props} />;
});

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea(
  { className, ...props },
  ref,
) {
  return <textarea ref={ref} className={cn(inputClasses, "min-h-[92px] resize-y leading-relaxed", className)} {...props} />;
});

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(function Select(
  { className, children, ...props },
  ref,
) {
  return (
    <select ref={ref} className={cn(inputClasses, "appearance-none bg-[right_0.9rem_center] pr-9", className)} {...props}>
      {children}
    </select>
  );
});

export function Toggle({
  checked,
  onChange,
  label,
  description,
  disabled,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: ReactNode;
  description?: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label
      className={cn(
        "flex cursor-pointer items-start justify-between gap-4 rounded-xl border border-white/[0.07] bg-ink-900/40 p-3.5 transition",
        !disabled && "hover:border-white/15",
        disabled && "cursor-not-allowed opacity-50",
      )}
    >
      <span className="min-w-0">
        <span className="block text-sm font-medium text-zinc-200">{label}</span>
        {description ? <span className="mt-0.5 block text-xs leading-relaxed text-zinc-500">{description}</span> : null}
      </span>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={cn(
          "relative mt-0.5 h-6 w-11 shrink-0 rounded-full border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet-400/70",
          checked ? "border-violet-400/50 bg-violet-600" : "border-white/15 bg-ink-700",
        )}
      >
        <motion.span
          className="absolute top-0.5 h-4.5 w-4.5 rounded-full bg-white shadow"
          style={{ height: 18, width: 18 }}
          animate={{ left: checked ? 22 : 3 }}
          transition={{ type: "spring", stiffness: 500, damping: 32 }}
        />
      </button>
    </label>
  );
}

export function Slider({
  value,
  min,
  max,
  step = 1,
  onChange,
  label,
  valueLabel,
  hint,
}: {
  value: number;
  min: number;
  max: number;
  step?: number;
  onChange: (value: number) => void;
  label: ReactNode;
  valueLabel?: ReactNode;
  hint?: ReactNode;
}) {
  const percent = ((value - min) / Math.max(max - min, 1e-6)) * 100;
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <span className="text-xs font-medium text-zinc-300">{label}</span>
        <span className="font-mono text-xs text-violet-300">{valueLabel ?? value}</span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
        className="clipforge-range w-full"
        style={{ background: `linear-gradient(to right, #8B5CF6 ${percent}%, rgba(255,255,255,0.09) ${percent}%)` }}
      />
      {hint ? <p className="text-[11px] leading-relaxed text-zinc-500">{hint}</p> : null}
    </div>
  );
}

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  className,
}: {
  options: Array<{ value: T; label: ReactNode }>;
  value: T;
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <div className={cn("inline-flex rounded-xl border border-white/10 bg-ink-900/70 p-1", className)}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          onClick={() => onChange(option.value)}
          className={cn(
            "rounded-lg px-3 py-1.5 text-xs font-medium transition",
            value === option.value ? "bg-violet-600 text-white shadow" : "text-zinc-400 hover:text-white",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Feedback                                                                    */
/* -------------------------------------------------------------------------- */

export function Alert({
  tone = "violet",
  title,
  children,
  className,
  icon,
}: {
  tone?: Tone;
  title?: ReactNode;
  children?: ReactNode;
  className?: string;
  icon?: ReactNode;
}) {
  const Icon = tone === "rose" ? AlertTriangle : tone === "emerald" ? CheckCircle2 : Info;
  return (
    <div className={cn("flex gap-3 rounded-xl border p-3.5 text-sm", toneClasses[tone], className)}>
      <div className="mt-0.5 shrink-0">{icon ?? <Icon className="h-4 w-4" />}</div>
      <div className="min-w-0">
        {title ? <div className="font-semibold">{title}</div> : null}
        {children ? <div className={cn("text-[13px] leading-relaxed", title ? "mt-1" : null, "opacity-90")}>{children}</div> : null}
      </div>
    </div>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <Loader2 className={cn("h-4 w-4 animate-spin text-violet-400", className)} aria-hidden />;
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-xl bg-white/[0.06]", className)} />;
}

export function EmptyState({
  icon,
  title,
  description,
  action,
  className,
}: {
  icon: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center rounded-2xl border border-dashed border-white/10 bg-white/[0.015] px-6 py-14 text-center", className)}>
      <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-violet-500/20 bg-violet-500/[0.08] text-violet-300">
        {icon}
      </div>
      <h3 className="font-display text-base font-semibold text-white">{title}</h3>
      {description ? <p className="mt-1.5 max-w-md text-sm leading-relaxed text-zinc-500">{description}</p> : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Modal                                                                       */
/* -------------------------------------------------------------------------- */

export function Modal({
  open,
  onClose,
  title,
  description,
  children,
  footer,
  width = "max-w-2xl",
}: {
  open: boolean;
  onClose: () => void;
  title?: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  width?: string;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
        >
          <div className="absolute inset-0 bg-black/70 backdrop-blur-sm" onClick={onClose} aria-hidden />
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label={typeof title === "string" ? title : "Dialog"}
            className={cn(
              "relative z-10 w-full overflow-hidden rounded-2xl border border-white/10 bg-ink-850 shadow-2xl",
              width,
            )}
            initial={{ opacity: 0, scale: 0.97, y: 12 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98, y: 8 }}
            transition={{ duration: 0.18 }}
          >
            <div className="flex items-start justify-between gap-4 border-b border-white/[0.07] px-5 py-4">
              <div>
                {title ? <h3 className="font-display text-base font-semibold text-white">{title}</h3> : null}
                {description ? <p className="mt-1 text-xs leading-relaxed text-zinc-400">{description}</p> : null}
              </div>
              <IconButton label="Close dialog" onClick={onClose} className="h-8 w-8 shrink-0">
                <X className="h-4 w-4" />
              </IconButton>
            </div>
            <div className="max-h-[70vh] overflow-y-auto px-5 py-4">{children}</div>
            {footer ? <div className="flex flex-wrap justify-end gap-2 border-t border-white/[0.07] px-5 py-3.5">{footer}</div> : null}
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}

/* -------------------------------------------------------------------------- */
/* Tabs                                                                        */
/* -------------------------------------------------------------------------- */

export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  className,
}: {
  tabs: Array<{ value: T; label: ReactNode; count?: number }>;
  value: T;
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <div className={cn("flex gap-1 overflow-x-auto rounded-xl border border-white/[0.07] bg-ink-900/60 p-1", className)}>
      {tabs.map((tab) => (
        <button
          key={tab.value}
          type="button"
          onClick={() => onChange(tab.value)}
          className={cn(
            "relative flex shrink-0 items-center gap-2 rounded-lg px-3.5 py-2 text-xs font-medium transition",
            value === tab.value ? "bg-white/[0.08] text-white" : "text-zinc-500 hover:text-zinc-200",
          )}
        >
          {tab.label}
          {tab.count != null ? (
            <span className="rounded-full bg-white/10 px-1.5 py-0.5 text-[10px] leading-none text-zinc-300">{tab.count}</span>
          ) : null}
        </button>
      ))}
    </div>
  );
}
