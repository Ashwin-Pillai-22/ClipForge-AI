import { lazy } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./components/AppShell";
import { DashboardPage } from "./pages/DashboardPage";

// The dashboard stays in the initial bundle; every other screen is split out
// so the first paint does not pay for the editor and export code.
const NewProjectPage = lazy(() =>
  import("./pages/NewProjectPage").then((module) => ({ default: module.NewProjectPage })),
);
const ProcessingPage = lazy(() =>
  import("./pages/ProcessingPage").then((module) => ({ default: module.ProcessingPage })),
);
const ReviewPage = lazy(() =>
  import("./pages/ReviewPage").then((module) => ({ default: module.ReviewPage })),
);
const EditorPage = lazy(() =>
  import("./pages/EditorPage").then((module) => ({ default: module.EditorPage })),
);
const ExportsPage = lazy(() =>
  import("./pages/ExportsPage").then((module) => ({ default: module.ExportsPage })),
);
const PublishingPage = lazy(() =>
  import("./pages/PublishingPage").then((module) => ({ default: module.PublishingPage })),
);
const SettingsPage = lazy(() =>
  import("./pages/SettingsPage").then((module) => ({ default: module.SettingsPage })),
);
const AutoProcessPage = lazy(() =>
  import("./pages/AutoProcessPage").then((module) => ({ default: module.AutoProcessPage })),
);
const LivePage = lazy(() =>
  import("./pages/LivePage").then((module) => ({ default: module.LivePage })),
);
const LiveDashboardPage = lazy(() =>
  import("./pages/LiveDashboardPage").then((module) => ({ default: module.LiveDashboardPage })),
);
const LiveClipsPage = lazy(() =>
  import("./pages/LiveClipsPage").then((module) => ({ default: module.LiveClipsPage })),
);

export function App() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<DashboardPage />} />
        <Route path="new" element={<NewProjectPage />} />
        <Route path="processing" element={<ProcessingPage />} />
        <Route path="processing/:projectId" element={<ProcessingPage />} />
        <Route path="auto-process" element={<AutoProcessPage />} />
        <Route path="auto-process/:runId" element={<AutoProcessPage />} />
        <Route path="live" element={<LivePage />} />
        <Route path="live/:sessionId" element={<LiveDashboardPage />} />
        <Route path="live-clips" element={<LiveClipsPage />} />
        <Route path="review" element={<ReviewPage />} />
        <Route path="review/:projectId" element={<ReviewPage />} />
        <Route path="editor" element={<EditorPage />} />
        <Route path="editor/:clipId" element={<EditorPage />} />
        <Route path="exports" element={<ExportsPage />} />
        <Route path="publishing" element={<PublishingPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
