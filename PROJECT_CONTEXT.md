# ClipForge AI - Project Context

## 1. Project Overview

**ClipForge AI** is a fully local, end-to-end AI video clipping studio that runs entirely on the user's machine. Users upload a long video or import a URL they own the rights to, get a real word-level transcript using Whisper, let a local LLM (Ollama or OpenAI-compatible) propose ranked short-form moments with transparent scores, and render polished vertical (9:16), landscape (16:9), or square (1:1) clips with face-aware reframing and mood-aware word-highlight ASS captions. Everything is real: Whisper, Ollama/LLM, FFmpeg, MediaPipe, and PySceneDetect do the actual work; every rendered file is verified with `ffprobe` before it is marked complete.

**Target users:** Content creators, editors, and hobbyists who want to edit long-form content into engaging short-form clips without moving assets to the cloud or using unreliable third-party services.

## 2. Technology Stack

### Backend
- **FastAPI 0.129.0** - Web framework with Pydantic models
- **SQLAlchemy 2.0.54** - ORM with SQLite (WAL mode)
- **Python 3.13** - Verified on Python 3.13
- **uvicorn 0.41.0** - ASGI server

### Libraries & APIs
- **faster-whisper 1.2.1** - CPU/GPU transcription with automatic CUDA→CPU int8 fallback
- **Ollama** - Local LLM for clip detection and mood analysis (default: `qwen2.5:3b`)
- **yt-dlp >=2026.1.15** - URL import with SSRF guards
- **FFmpeg 8.0.1** - Video capture, processing, rendering (absolute path supported via `FFMPEG_BINARY`)
- **FFprobe** - Media verification
- **MediaPipe 1.2.2** - Face detection and tracking
- **PySceneDetect 0.7.3** - Content-aware scene cuts
- **OpenCV 4.13.0.92** - Computer vision utilities
- **cryptography 46.0.5** - OAuth token encryption

### Frontend
- **React 19.2.0** - UI framework
- **TypeScript 5.9.3** - Type safety
- **TailwindCSS 3.4.18** - Utility-first CSS
- **Framer Motion 12.23.24** - Smooth animations
- **@tanstack/react-query 5.90.2** - Server state management
- **react-router-dom 7.9.4** - Client routing
- **Vite 7.1.9** - Build tool

### Database & Storage
- **SQLite** - Single-file database at `backend/storage/clipforge.db` (WAL mode)
- **Filesystem storage**:
  - `backend/storage/uploads/` - Original source videos
  - `backend/storage/audio/` - Extracted 16 kHz mono WAV for transcription
  - `backend/storage/transcripts/` - JSON transcript data
  - `backend/storage/clips/` - Rendered MP4s + captured ASS captions
  - `backend/storage/thumbnails/` - Poster images
  - `backend/storage/publish-thumbnails/` - Custom YouTube thumbnails
  - `backend/storage/exports/` - ZIP bundle cache
  - `backend/storage/live/buffer/{session_id}/` - Rolling FFmpeg segments
  - `backend/storage/live/clips/{live_clip_id}/` - Raw live captures
  - `backend/storage/live/thumbnails/{live_clip_id}.jpg` - Live thumbnail previews
  - `backend/storage/models/` - MediaPipe/FaceCam, Whisper model weights

### Environment Configuration
Key settings: `OLLAMA_MODEL`, `OLLAMA_FALLBACK_MODEL`, `LLM_TIMEOUT_SEC`, `WHISPER_MODEL`, `WHISPER_DEVICE` (auto/cpu/cuda), `TARGET_CLIP_MIN_SEC`, `MAX_CANDIDATES`, `RENDER_FPS`, `RENDER_CRF`, `STORAGE_ROOT`, `DISK_SAFETY_MARGIN_MB`.

## 3. Architecture

### Systems Layer
- **FastAPI application** (`backend/app/main.py`) with lifespan management
- **Single-threaded job worker** (`workers/processing_worker.py`) - All jobs run sequentially to avoid RAM spikes
- **Publishing scheduler** (`services/publishing/service.py`) - Parallel to jobs, independent per-platform
- **Auto-process scheduler** (`services/auto_process/service.py`) - One-pass add-on workflow

### Data Flow
1. **Ingest** → Upload (`POST /api/projects`) or URL (`POST /api/projects/from-url`) → Probe (`ffprobe`)
2. **Analysis** → Extract audio → Transcribe (`faster-whisper`) → Detect scenes (`PySceneDetect`)
3. **Detection** → Split text into chunks (LLM or simple sentence split) → Detect moments (`LLM`)
4. **Ranking** → Composite score with weighted LLM dimensions + transcript-derived signals
5. **Mood** → LLM mood detection (assumes no failure; deterministically falls back to heuristics)
6. **Refine** → API returns ranked clips with score breakdowns
7. **Render** → FFmpeg H.264/AAC with mood-aware ASS captions, face refocus, loudness normalization
8. **Verify** → `ffprobe` confirms duration, canvas, codecs, file size
9. **Publish** → Background jobs upload to YouTube/Instagram via APIs (mocked in tests)

### Live Feature Architecture
- **LiveStreamManager** (`services/live/manager.py`) - Sessions, buffering, chat monitoring, auto/manual clipping
- **PlatformAdapter** - YouTube (`services/live/youtube_live.py`), Twitch (`services/live/twitch_live.py`), direct HLS (`services/live/resolve.py`)
- **RollingBufferManager** (`services/live/rolling_buffer.py`) - FFmpeg segment buffering, per-launch CSV list, persisted per-launch timestamp anchors, contiguous usable-run tracking, stall detection, stale-capture reaping
- **ChatPulseDetector** (`services/live/chat_pulse.py`) - Chat velocity, reaction keywords, unique participants, emoji/emote scoring
- **LiveClipGenerator** (`services/live/clip_generator.py`) - Creates hidden Project (`source_type="live"`) + Clip, prep jobs; clamps requested ranges to real footage and reuses a moment's existing clip
- **ChatMonitor** (`services/live/chat_monitor.py`) - Persistent chat history, background polling (YouTube Data API or IRC)

**Components communicate via:** FastAPI API routes, SQLAlchemy models, job queue (`workers/queue.py`), shared session state (in-memory objects for active live sessions).

**Moment lifecycle:** `DETECTED → PENDING → PROCESSING → CLIPPED` (or `DUPLICATE` / `FAILED`). Pending moments are durable DB rows, so a reconnect or backend restart requeues them; an explicit stop or exhausted reconnect marks them `FAILED` with the real reason. One serial clip worker per runtime and a per-runtime `clip_lock` prevent duplicate files for the same moment.

**Buffer reporting:** `stats_json.buffer_state` is one of `initializing | filling | ready | recovering | error`. `buffer_seconds`/`available_seconds` are the newest contiguous run of finalized segments (never the wall clock), `target_seconds` is the configured target, `progress` is the ratio, and `stalled_for` is the seconds since the media timeline last advanced.

**Pipeline latency optimizations:** Detection/chat starts before the first finalized buffer segment; media signal decoding runs on its own sampler thread. The capture generator passes its `MediaInfo` and thumbnail path through the `live_clip` job, so preparation does not probe or thumbnail the same file again. Transcripts are cached in a fingerprinted sidecar keyed by media path, bytes, mtime and ASR settings, so retries/repreparation reuse identical audio instead of re-running Whisper. A failed CUDA runtime is persisted in `storage/cuda-unavailable.json`, so `WHISPER_DEVICE=auto` goes directly to CPU on later jobs. The global single worker stays for VRAM safety but claims `live_clip` first, then higher-priority renders, then ordinary jobs. Per-session moment queues are bounded (`LIVE_CLIP_QUEUE_MAXSIZE`); when saturated, lower-score moments are skipped rather than accumulating indefinitely.

**Latency metrics:** `LiveClip.signals_json.latency_ms` and `Job.payload_json.timings_ms` carry stage timings (`job_wait`, `moment_to_job`, `capture_to_job`, `probe`, `thumbnail`, `audio_extraction`, `capture_to_transcription`, `transcription`, `transcript_processing`, `clip_metadata`, `job_total`, `moment_to_ready`). `PulseScore.signals_json.evaluation_ms` records event-detection time. `LiveStreamSession.stats_json` exposes `clip_queue_depth`, `clip_queue_dropped`, `last_moment_to_clip_ms`, `avg_moment_to_clip_ms`, `last_transcription_ms`, `transcript_cache_hits`, `signal_sample_ms` and `latest_media_signals`; the Live Dashboard shows the key values. Render reuse is keyed by source fingerprint plus render settings, so an unchanged clip output is not re-encoded.

### Hidden Projects
Live clips create hidden (`source_type="live"`) Projects that are excluded from:
- Normal project library lists
- Aggregate stats and download reports

Clips are accessible via `/api/live/clips` and the specialized `/live-clips` page. Once rendered, they also appear in `/api/exports` with `is_live: true`, a **Live** badge in the Exports UI, and inclusion in export ZIP bundles. `LiveClipOut.render_status` reports the underlying Clip status (`RENDERING`/`COMPLETED`/`FAILED`); `render_error` carries failure detail separately.

## 4. Project Structure

### Backend Directory Layout
```
backend/
├── app/
│   ├── api/           # FastAPI endpoints (accounts, auto_process, clips, exports, facecam, files, jobs, live, projects, publishing, system)
│   ├── core/          # Exceptions, logging, progress, config
│   ├── db/            # SQLAlchemy models, session
│   ├── schemas/       # Pydantic schemas (clip, live, job, metadata, publishing, social, auto_process)
│   ├── services/      # Business logic (auto_process, audio_extractor, clip_ranker, export_manager, face_tracker, metadata_generator, moment_detector, mood_detector, publishing/... transcriber, video_analyzer, video_editor, live/...)
│   └── workers/       # Job state machines, queue
├── scripts/
│   └── e2e_smoke.py
└── tests/             # pytest tests (test_api.py, test_cli, test_caption_moods.py, test_live.py, test_llm_fallback.py, test_mood.py, test_pipeline_integration.py, test_publishing.py, test_publishing_api.py, test_render_quality.py, test_subtitles.py)
```

### Frontend Directory Layout
```
frontend/
├── public/
├── src/
│   ├── components/   # AppShell, AutoProcessConfigPanel, CaptionOverlay, ErrorBoundary, FacecamLayoutSelector, JobCard, ProjectCard, PublishDialog, ScoreBreakdown, StatCard, StatusBadges, Toasts, ui, UploadMetadataPanel, VideoPreview, live/
│   ├── lib/          # api.ts, queries.ts, status.ts, types.ts, live.ts
│   ├── pages/        # DashboardPage, EditorPage, ExportsPage, LiveClipsPage, LiveDashboardPage, LivePage, NewProjectPage, PublishingPage, ProcessingPage, ReviewPage, SettingsPage
│   ├── App.tsx
│   └── main.tsx
└── package.json
```

## 5. Implemented Features

### Core Pipeline (Completed)
✅ Upload drag-and-drop + URL import (SSRF guard)
✅ Media probe, audio extract, Whisper transcription (CUDA→CPU fallback)
✅ Scene detection (PySceneDetect)
✅ LLM-based clip detection (Ollama by default)
✅ Deterministic weighted ranking (Hook 25%, Emotion 20%, Standalone 20%, Value 15%, Story 10%, Pacing 10%)
✅ Mood detection (8 moods, 7 animations) with fallback heuristics
✅ Facecam detection and layout selection (gam play+facecam, gameplay only, facecam only, off)
✅ Face-aware reframe (MediaPipe, center crop)
✅ Mood-aware ASS captions (word/sentence reveal, aspect scaling)
✅ FFmpeg rendering (H.264/AAC, 720p/1080p, CRF, loudness, music)
✅ FFmpeg verification (`ffprobe`)
✅ Export (MP4 download, caption download, regenerate, ZIP)
✅ Task cancellation, retry
✅ Job persistence and restart recovery

### Publishing (Completed)
✅ YouTube Shorts publishing (OAuth, retry/backoff, 308/Retry-After, thumbnails)
✅ Instagram Reels publishing (OAuth, public media URL)
✅ Auto-process & publish (one-pass add-on)
✅ Job idempotency (clip_id:platform:render_fingerprint)
✅ Cross-platform parallel
✅ Token encryption (Fernet)
✅ Stage status tracking

### Live Feature (Completed)
✅ YouTube capture (yt-dlp HLS, audio URL selection)
✅ YouTube chat (official Data API, backfill skip, dedupe, token refresh)
✅ ChatPulse scoring (40/30/20/10 weighted)
✅ Configurable pre/post event, min score, sensitivity
✅ Durable auto-clip worker (`PENDING → PROCESSING → CLIPPED/FAILED`) with merge, cooldown, overlap rejection, multiple signals required
✅ Manual clip (30/40/60/90s + custom) that clamps to available footage instead of requiring the full buffer
✅ Rolling capture (3s segments, CSV timing, persisted per-launch anchors)
✅ Buffer states and real contiguous usable duration (`initializing/filling/ready/recovering/error`)
✅ Session persistence (epoch, buffer, pending moments) across backend restarts
✅ Hidden Project/Clip (`source_type="live"`)
✅ Live prep as `live_clip` job
✅ Real-time dashboard (React Query polling)
✅ API endpoints for sessions, clips, dashboard, manual clip, render/captions/video
✅ Stop/redirect keeps clips, no dupes, pause/resume/stop/reconnect
✅ Incomplete segment rejection, forced transcode
✅ Error messages preserved in ViralMomentDetection
✅ Stale FFmpeg capture reaping via persisted `capture.pid` + `psutil`
- ⚠️ Draft for Twitch IRC (no testing)

### Recent Fixes (Applied)
✅ Fixed missing backend/.env
✅ Fixed FFmpeg/FFprobe absolute paths
✅ YouTube OAuth connected, token refresh verified
✅ YouTube publishing hardening (retries, 308/Retry-After, token revocation)
✅ Facecam backend+frontend, migration, tests
✅ Auto process & publish backend+frontend
✅ Live backend foundation, worker/API integration
✅ Live frontend types/API/hooks
✅ README + .env.example updated
✅ Audio selection fix for YouTube audio-only HLS
✅ Per-launch timestamp anchoring
✅ Segment numbering continuity across restarts
✅ Runtime epoch persistence across backend restarts
✅ Clip accuracy fix (duration verification, launch-gap rejection)
✅ Segment granularity fix (forced -sc_threshold 0)
✅ No-audio clip fix (validate=False probe)
✅ Silent live clip render fix (allow live projects without transcript)
✅ Moment diagnostics (error column, reason preservation)
✅ Auto-clip FK fix (flush LiveClip before setting moment.live_clip_id)
✅ Stable per-launch anchors persisted in `anchors.json` (burst-written segment mtimes no longer shift the timeline)
✅ Cleanup based on the newest usable segment, not wall clock (capture stalls can no longer delete all footage)
✅ Media-timeline stall detection restarts FFmpeg instead of waiting forever
✅ Durable pending moments, requeue on reconnect/restart, stale `PROCESSING` recovery
✅ Manual range clamping (60s request with 45s available saves a 45s clip)
✅ Moment idempotency and duplicate recheck after clamping
✅ Real buffer states and UI progress/labels
✅ Orphaned FFmpeg capture reaping on backend startup

## 6. Current Development State

### Active Work
Live clipping reliability pass is complete: durable moment lifecycle, real buffer states, manual clamping, stall recovery and orphan-process cleanup are implemented and verified. Detected-moment clipping now uses continuous footage across FFmpeg reconnects, clamps to what is genuinely buffered, waits only briefly for manual clicks, and reports actual available/required ranges when footage has expired.

### Verification (2026-11-17)
- Real HLS integration: synthetic live stream captured into the rolling buffer, 4.0s manual slice produced a decodable MP4 with audio, capture restart continued segment numbering (2 → 5) and persisted a second anchor, and the trailing segment was finalized on stop.
- Real auto-clip integration: a durable PENDING moment was processed by the serial worker into a 7.73s decodable MP4 with thumbnail; a second worker pass reused the same clip (no duplicate row).
- Real reconnect integration: footage from two FFmpeg launches stayed usable (0.17–12.84s, two anchors); a detected-moment clip spanning both launches produced an 8.98s decodable MP4 with audio, a cross-launch slice decoded, and an out-of-range request returned the actual buffered numbers.
- Backend: 49 live tests and 220 total tests pass.
- Frontend: `npm run lint` and `npm run build` pass (only the pre-existing >500 kB chunk warning).

### Outstanding Bugs
1. **CUDA transcription hang** - Intermittent hang when loading Whisper model on CUDA (environment issue, not design flaw). CPU fallback is reliable.
2. **Legacy dev database rows** - The local dev DB still contains a few old Twitch live clips stuck in `PROCESSING`/`QUEUED` and one `CONNECTED` session from earlier manual testing. They are not produced by the current code path and can be removed manually if desired.

### Test Status
✅ Backend tests: 49 live tests passing. Full backend suite passes (220 tests).
✅ Frontend: `npm run lint` passes, `npm run build` succeeds.

### Infrastructure
- Backend: uvicorn on port 8000
- Frontend: Vite dev server on port 5173

## 7. Important Technical Decisions

### Core Pipeline
- **Single-threaded worker** - Avoids RAM spikes (sequential rendering)
- **Whisper as transcription source** - CUDA→CPU int8 fallback by faster-whisper
- **Deterministic scoring** - Weights/clamping defined in code (no ML model)
- **Mood never fails** - Deterministic fallback if LLM times out
- **Facecam as layer** - Non-fatal detection, cached by fingerprint

### Job Controls
- **Cancel confirmation** - Cancel buttons open a real modal first, then re-fetch the job so a stale row shows "Already finished" instead of a 409 error.
- **Pause/Resume** - Pausing stores the previous status/stage in `payload_json._pause_state`, sets `PAUSED`, and signals the local queue. The worker blocks at the next real progress checkpoint; Resume restores the saved stage. Retry is still limited to `FAILED`/`CANCELLED` jobs.

### Live
- **Reuse editing pipeline** - Hidden `source_type="live"` Projects exclude from project lists and stats; rendered clips appear in Exports marked Live
- **Additive DB tables** - `LiveStreamSession`, `LiveClip`, `ChatActivityEvent`, `ViralMomentDetection`
- **Per-launch CSV lists** - Each FFmpeg launch writes fresh `segments*.csv` for timeline across reconnects
- **One persisted anchor per launch** - `anchors.json` records the wall-clock/media offset the first time a launch is seen. FFmpeg writes buffered segments in bursts, so recomputing the anchor from surviving mtimes after cleanup would shift the whole timeline.
- **Timeline-based cleanup** - The retention threshold follows the newest finalized segment end, not the wall clock, so a stalled capture keeps its playable footage. Pending clip ranges are protected with `keep_from`.
- **Single continuous media timeline** - Segment times are anchored to wall clock per launch, so finalized segments from consecutive launches are concatenated as long as their timelines touch. A real capture gap (>2s) still splits the usable run. Breaking on the launch name used to discard up to 120s of contiguous footage after every reconnect and caused false "Not enough usable footage" errors.
- **Continuous numbering** - Segment numbering continues past existing files and uses the next unused CSV list index after a backend restart.
- **Durable moments** - `ViralMomentDetection` rows are the queue. Pending rows survive shutdown/restart; explicit stop and exhausted reconnect mark them `FAILED` with a real reason.
- **Serialized generation** - One clip worker per runtime plus a per-runtime `clip_lock`; post-event waiting happens before the lock so a slow auto clip cannot block a manual capture.
- **Clamp, don't reject** - Requests are clamped to the contiguous usable range (`allow_partial=True` for manual clips). A 60s request with 45s available saves a 45s clip; auto clips clamp the pre-event side.
- **Stall recovery** - The supervisor restarts FFmpeg when the media timeline stops advancing for `LIVE_SEGMENT_STALL_SEC`, not only when the process exits.
- **Stale capture reaping** - Each capture writes `capture.pid`; startup terminates only FFmpeg processes whose command line references that session directory.
- **Real-time via polling** - React Query 1–2s polling (no WebSocket)
- **Forced transcode** - `-sc_threshold 0` guarantees 3s segments

### Publishing
- **Platform queues** - Independent background jobs (one can succeed while other fails)
- **Idempotency** - `clip_id + platform + render_fingerprint` as unique key
- **Token encryption** - Fernet, never return to browser
- **Instagram media URL** - HMAC-signed expiring URLs, no localhost fallback
- **Thumbnail support** - Optional, never fails upload

## 8. Pending Tasks

### Immediate Next Steps
1. **Test a public Twitch stream** - Twitch IRC chat and clip capture remain unverified against a real channel.
2. **Clean legacy dev rows** - Optionally delete the stale Twitch sessions/clips produced before the durable moment lifecycle existed.
3. **Exercise in the running UI** - Start backend + frontend, connect a live stream, confirm buffer labels, manual clamp messaging and pending/processing moment badges update live.

### Outstanding Bugs (Blocked)
1. **CUDA transcription hang** - Document `WHISPER_DEVICE=cpu` as more reliable. Possibly force CPU in production.

## 9. Coding Guidelines

### Backend
- Follow existing naming: `cap_CamelCase` for classes, `snake_case` for functions/modules, `SCREAMING_SNAKE` for constants
- Use Pydantic schemas for API I/O
- Always use SQLAlchemy async session via `session_scope()`
- Raise appropriate AppError subclasses with code/error/hint
- Use `get_logger("module_name")` with appropriate levels
- Use ProgressReporter for workers
- FFmpeg via `run_command()`, verify with `ffprobe`
- Test with pytest and TestClient; mock HTTP calls
- Type annotate all new functions

### Frontend
- Follow existing patterns (api.ts + queries.ts for API, components/*.tsx for UI)
- Use React Query hooks for server state
- Use TypeScript (avoid any)
- Responsive design with TailwindCSS breakpoints
- Dark theme consistency
- Error handling with try/catch and toast component
- Run `npm run lint` before commit, `npm run build` passes

### Modifying Existing Code
- No unnecessary rewrites in existing components (reuse handlers/state)
- Preserve existing APIs/schemas (add, don't break)
- Test new features and edge cases
- Keep logging consistent (levels, structure)
- Database: additive only (new columns via create_all)
- Hidden projects must stay hidden from project lists and stats (filter source_type="live"), but rendered live clips are visible in Exports
- Preserve session state (epoch, buffer in memory)
- Always use absolute paths for FFmpeg/FFprobe if in .env