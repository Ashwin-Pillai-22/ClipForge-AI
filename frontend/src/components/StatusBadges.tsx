import type { ClipStatus, JobStatus, ProjectStatus } from "../lib/types";
import { CLIP_STATUS, JOB_STATUS, PROJECT_STATUS } from "../lib/status";
import { Badge } from "./ui";

export function ProjectStatusBadge({ status }: { status: ProjectStatus }) {
  const meta = PROJECT_STATUS[status] ?? { label: status, tone: "slate" as const };
  return (
    <Badge tone={meta.tone} dot>
      {meta.label}
    </Badge>
  );
}

export function ClipStatusBadge({ status }: { status: ClipStatus }) {
  const meta = CLIP_STATUS[status] ?? { label: status, tone: "slate" as const };
  return (
    <Badge tone={meta.tone} dot>
      {meta.label}
    </Badge>
  );
}

export function JobStatusBadge({ status }: { status: JobStatus }) {
  const meta = JOB_STATUS[status] ?? { label: status, tone: "slate" as const };
  return (
    <Badge tone={meta.tone} dot>
      {meta.label}
    </Badge>
  );
}
