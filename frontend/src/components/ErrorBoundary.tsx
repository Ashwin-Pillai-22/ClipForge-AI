import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle } from "lucide-react";

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("ClipForge UI crashed", error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="flex min-h-screen items-center justify-center bg-ink-950 p-6 text-zinc-200">
        <div className="max-w-lg rounded-2xl border border-rose-500/30 bg-ink-850 p-6 shadow-2xl">
          <div className="mb-4 flex h-11 w-11 items-center justify-center rounded-xl bg-rose-500/10 text-rose-400">
            <AlertTriangle className="h-5 w-5" />
          </div>
          <h1 className="font-display text-lg font-semibold text-white">Something broke in the interface</h1>
          <p className="mt-2 text-sm leading-relaxed text-zinc-400">
            The backend may still be processing your video. Reload the page to reconnect. If this keeps
            happening, check the browser console for the stack trace.
          </p>
          <pre className="mt-4 max-h-40 overflow-auto rounded-xl bg-black/40 p-3 text-[11px] leading-relaxed text-rose-300">
            {this.state.error.message}
          </pre>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="mt-5 rounded-xl border border-violet-400/30 bg-violet-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-violet-500"
          >
            Reload ClipForge
          </button>
        </div>
      </div>
    );
  }
}
