import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, RotateCcw, Square } from "lucide-react";

import { api } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { isJobActive } from "../lib/status";
import type { Job } from "../lib/types";
import { useToast } from "./Toasts";
import { Button, Modal } from "./ui";

const TERMINAL_STATUSES = new Set(["COMPLETED", "FAILED", "CANCELLED"]);

export function JobActions({ job, size = "sm" }: { job: Job; size?: "sm" | "md" }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    void queryClient.invalidateQueries({ queryKey: ["projects"] });
    void queryClient.invalidateQueries({ queryKey: ["stats"] });
    void queryClient.invalidateQueries({ queryKey: ["project", job.project_id] });
  };

  const cancel = useMutation({
    mutationFn: () => api.cancelJob(job.id),
    onSuccess: () => {
      toast.info("Cancellation requested", "The worker stops at the next safe checkpoint.");
      setConfirmCancelOpen(false);
      invalidate();
    },
    onError: (error) => toast.error("Could not cancel job", errorMessage(error)),
  });

  const pause = useMutation({
    mutationFn: () => api.pauseJob(job.id),
    onSuccess: () => {
      toast.info("Pausing job", "The worker will pause at the next safe checkpoint.");
      invalidate();
    },
    onError: (error) => toast.error("Could not pause job", errorMessage(error)),
  });

  const resume = useMutation({
    mutationFn: () => api.resumeJob(job.id),
    onSuccess: () => {
      toast.success("Job resumed", "The worker continues from the saved checkpoint.");
      invalidate();
    },
    onError: (error) => toast.error("Could not resume job", errorMessage(error)),
  });

  const retry = useMutation({
    mutationFn: () => api.retryJob(job.id),
    onSuccess: () => {
      toast.success("Retry queued", "The local worker will pick it up next.");
      invalidate();
    },
    onError: (error) => toast.error("Could not retry job", errorMessage(error)),
  });

  const confirmCancel = async () => {
    try {
      const fresh = await api.getJob(job.id);
      if (TERMINAL_STATUSES.has(fresh.status)) {
        toast.info(
          "Already finished",
          `Job ${fresh.id.slice(0, 12)}… is ${fresh.status.toLowerCase()}, so there is nothing to cancel.`,
        );
        setConfirmCancelOpen(false);
        invalidate();
        return;
      }
      cancel.mutate();
    } catch (error) {
      toast.error("Could not check job status", errorMessage(error));
    }
  };

  const busy = cancel.isPending || pause.isPending || resume.isPending || retry.isPending;
  const active = isJobActive(job.status);
  const currentStep =
    job.status === "PAUSED"
      ? String((job.payload_json?._pause_state as { stage?: string } | undefined)?.stage || job.stage)
      : job.status;

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        {active && job.status !== "PAUSED" ? (
          <Button
            size={size}
            variant="outline"
            icon={<Pause className="h-3 w-3" />}
            onClick={() => pause.mutate()}
            disabled={busy}
          >
            Pause
          </Button>
        ) : null}
        {active && job.status === "PAUSED" ? (
          <Button
            size={size}
            variant="success"
            icon={<Play className="h-3 w-3" />}
            onClick={() => resume.mutate()}
            disabled={busy}
          >
            Resume
          </Button>
        ) : null}
        {active ? (
          <Button
            size={size}
            variant="danger"
            icon={<Square className="h-3 w-3" />}
            onClick={() => setConfirmCancelOpen(true)}
            disabled={busy}
          >
            Cancel
          </Button>
        ) : null}
        {!active && (job.status === "FAILED" || job.status === "CANCELLED") ? (
          <Button
            size={size}
            variant="outline"
            icon={<RotateCcw className="h-3 w-3" />}
            onClick={() => retry.mutate()}
            disabled={busy}
          >
            Retry
          </Button>
        ) : null}
      </div>

      <Modal
        open={confirmCancelOpen}
        onClose={() => setConfirmCancelOpen(false)}
        title="Cancel this job?"
        description="The worker stops at the next safe checkpoint. Completed work stays on disk."
        width="max-w-md"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmCancelOpen(false)} disabled={cancel.isPending}>
              Keep running
            </Button>
            <Button
              variant="danger"
              icon={<Square className="h-3 w-3" />}
              loading={cancel.isPending}
              onClick={() => void confirmCancel()}
            >
              Cancel job
            </Button>
          </>
        }
      >
        <div className="space-y-2 text-xs text-zinc-400">
          <div className="flex items-center justify-between gap-3 rounded-lg border border-white/[0.07] bg-ink-900/50 px-3 py-2">
            <span className="text-zinc-500">Job</span>
            <span className="font-mono text-zinc-300">{job.id}</span>
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-white/[0.07] bg-ink-900/50 px-3 py-2">
            <span className="text-zinc-500">Type</span>
            <span className="text-zinc-300">{job.kind === "render" ? "Render" : "Analysis"}</span>
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-white/[0.07] bg-ink-900/50 px-3 py-2">
            <span className="text-zinc-500">Current step</span>
            <span className="text-zinc-300">{currentStep.replace(/_/g, " ")}</span>
          </div>
          <p className="pt-1 leading-relaxed text-zinc-500">
            You can retry a cancelled job from the processing page. Nothing is deleted.
          </p>
        </div>
      </Modal>
    </>
  );
}
