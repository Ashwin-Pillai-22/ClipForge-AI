# ClipForge AI — Architecture

## 1. System overview

```
┌────────────────────────────┐        REST / JSON        ┌──────────────────────────────┐
│  React + Vite + Tailwind   │ ────────────────────────► │  FastAPI (uvicorn)           │
│  Dashboard / Studio /      │ ◄──────────────────────── │  api/* routers               │
│  Editor / Exports          │      polling (1.5 s)      │  schemas (Pydantic v2)       │
└────────────────────────────┘                           └───────────┬──────────────────┘
                                                                     │ SQLAlchemy 2.0
                                                                     ▼
                                                          ┌──────────────────────────┐
                                                          │ SQLite (WAL)             │
                                                          │ projects / jobs / clips  │
                                                          │ transcripts              │
                                                          └───────────┬──────────────┘
                                                                     │ queue poll
                                                                     ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ Worker thread (single GPU-friendly lane, extensible to Celery/Redis)                   │
│                                                                                        │
│  probe > audio > transcribe > detect > rank > detect mood > [render clip]              │
│  ffprobe   ffmpeg  faster-whisper  Ollama/OpenAI  Python  Ollama   ffmpeg+libass       │
└────────────────────────────────────────────────────────────────────────────────────────┘
                                                                     │
                                                                     ▼
                          storage/{uploads,audio,transcripts,clips,thumbnails,exports,music}
```

### Design principles

1. **Every stage is a service with a typed contract.** Services are pure-ish functions/classes that take paths + config and return dataclasses/Pydantic models. They can be unit-tested without HTTP.
2. **The worker never touches request state.** It re-reads the DB row, works from disk paths, and writes results transactionally.
3. **AI is optional but never faked.** If Ollama/OpenAI is unreachable, clip detection fails with an actionable message; there is no hardcoded candidate list. Mood detection is the one exception: it degrades to a deterministic heuristic so a caption style is always available.
4. **Rendering is verified.** A clip is `COMPLETED` only after ffprobe confirms streams + duration tolerance + non-zero size.
5. **Progress is derived.** Each stage reports `completed_units / total_units` from real work.

---

## 2. Backend layout

```
backend/
  app/
    main.py                  # app factory, CORS, static mounts, lifespan (worker start)
    config.py                # pydantic-settings, paths, model + render defaults
    api/
      deps.py                # DB session dependency, id helpers
      projects.py            # create/list/get/delete, upload, youtube ingest, analyze
      jobs.py                # get/retry/cancel/list, SSE-ish log polling
      clips.py               # list/get/patch/approve/reject/render/render-approved
      exports.py             # metadata, file streaming, ZIP bundle, regenerate
      settings.py            # runtime capability report (ffmpeg, whisper, ollama)
    core/
      logging.py             # structured JSON-ish logging + job log sink
      exceptions.py          # AppError hierarchy + handlers
      security.py            # safe filename, path containment, URL validation
      progress.py            # ProgressReporter
    db/
      session.py             # engine, SessionLocal, init_db
      models.py              # Project, Job, Clip, Transcript
    schemas/
      project.py, job.py, clip.py, processing.py, settings.py, mood.py
    services/
      video_analyzer.py      # ffprobe metadata + validation
      audio_extractor.py     # ffmpeg → 16k mono wav
      transcriber.py         # faster-whisper, word timestamps, progress
      llm/
        base.py              # ChatProvider protocol + JSON call helper
        ollama.py            # /api/chat, format=json
        openai_compat.py     # /v1/chat/completions, response_format json_object
        factory.py
      moment_detector.py     # chunking + prompt + validation + merge
      clip_ranker.py         # weighted scoring, dedupe, overlap, boundaries
      mood_detector.py       # batched mood call, validation, cache, fallback
      face_tracker.py        # MediaPipe → Haar fallback, keyframes, crop expr
      scene_detector.py      # PySceneDetect cut list (used as scoring hint)
      subtitle_generator.py  # ASS generation, presets, moods, animations
      video_editor.py        # filtergraph builder + render + verify
      export_manager.py      # thumbnails, ZIP, file metadata
      youtube.py             # yt-dlp download with validation
      prompts.py             # prompt templates (versioned, incl. mood prompt)
    workers/
      queue.py               # JobQueue abstraction (local implementation)
      processing_worker.py   # orchestration state machine
  tests/
    test_clip_ranker.py
    test_timestamps.py
    test_subtitles.py
    test_pipeline_integration.py
  storage/...
  requirements.txt
  .env.example
```

### Why SQLAlchemy over SQLModel

SQLAlchemy 2.0 typed `Mapped[]` models keep ORM and Pydantic concerns separate, which matters here because clip metadata is a mix of relational columns and JSON blobs. Pydantic schemas live in `schemas/` and are the API contract.

### Data model

```python
Project(id, title, source_type, source_path, original_filename, status,
        duration, width, height, fps, has_audio, audio_channels, size_bytes,
        language, thumbnail_path, settings_json, error, created_at, updated_at)

Job(id, project_id, kind, status, stage, progress, message, error,
    logs_json, attempts, cancel_requested, created_at, started_at, finished_at)

Transcript(id, project_id, language, language_probability, duration,
           segments_json, words_json, path)

Clip(id, project_id, start, end, duration, title, hook, description, category,
     reason, transcript, scores_json, composite_score, status,
     render_settings_json, mood_json, output_path, thumbnail_path, file_size,
     render_ms, render_command, render_error, created_at, updated_at)
```

Clip statuses: `SUGGESTED → APPROVED | REJECTED → RENDERING → COMPLETED | FAILED`.

Job statuses: `UPLOADED, QUEUED, ANALYZING, TRANSCRIBING, DETECTING_CLIPS, RANKING_CLIPS, RENDERING, COMPLETED, FAILED, CANCELLED`.

### Concurrency model

- FastAPI runs on uvicorn (async I/O). DB sessions are per-request.
- A **single daemon worker thread** polls for the oldest `QUEUED` job every 1 s. This avoids VRAM contention between whisper and the LLM, which is critical on a 4 GB GPU.
- Rendering uses a small thread pool (`RENDER_WORKERS`, default 1) so multiple clips don't thrash CPU/GPU encoders.
- Cancellation is a `threading.Event` per job id, checked between stages and inside long loops (transcription segments, chunk calls, per-clip renders).
- The queue is an interface (`JobQueue`) with `LocalJobQueue` today; a Redis/Celery implementation can replace it without touching routers.

### Progress model

| Stage | Unit | Weight |
| --- | --- | --- |
| ANALYZING | ffprobe + audio extract | 5% |
| TRANSCRIBING | audio seconds processed | 45% |
| DETECTING_CLIPS | transcript chunks completed | 25% |
| RANKING_CLIPS | candidate validation passes | 5% |
| RENDERING | clips rendered / total | 20% |

Rendering progress is reported on the job only while the analyze job owns it; individual clip renders get their own `render` job so progress is precise.

---

## 3. AI pipeline

### 3.1 Transcription

- `faster-whisper` with `WhisperModel(size, device, compute_type)`.
- Device selection: `cuda` if `ctranslate2` reports a CUDA device and `WHISPER_DEVICE=auto`, else `cpu`.
- Compute types: `float16` (GPU), `int8` (CPU).
- `vad_filter=True`, `word_timestamps=True`, `beam_size=5`, `condition_on_previous_text=False` (reduces hallucination loops on long podcasts).
- Progress derived from `segment.end / duration`.
- Output normalized to:
  ```json
  {"language":"en","language_probability":0.98,
   "segments":[{"id":0,"start":0.0,"end":3.2,"text":"...","words":[{"start":..,"end":..,"word":"..","probability":..}]}]}
  ```
- Missing audio → job fails with `NO_AUDIO` and a retry hint. Corrupt media → `MEDIA_UNREADABLE`.

### 3.2 Highlight detection

1. Build overlapping chunks: target ≤ 7 min of transcript, ≤ 9000 chars, with 45 s of leading context repeated.
2. For each chunk, call the LLM with a system prompt encoding editorial rules (standalone context, hook, payoff, no mid-sentence cuts, duration window).
3. Segments are presented as `[start–end] S1: text` lines. The model must return JSON:
   ```json
   {"clips":[{"start":12.4,"end":48.9,"title":"...","hook":"...",
              "description":"...","category":"insight","reason":"...",
              "opening_line":"...","closing_line":"..."}]}
   ```
4. Pydantic validates. A single repair retry sends the validation error back to the model.
5. Timestamps are snapped to the nearest segment boundary within ±2.5 s and clamped to the chunk range.
6. Candidates are merged across chunks, then scored.

LLM providers:
- **Ollama** (default): `POST /api/chat`, `stream=false`, `format="json"`, `options={temperature:0.35, num_ctx:8192}`.
- **OpenAI-compatible**: `POST {base_url}/chat/completions`, `response_format={"type":"json_object"}`, bearer key from env.
- Timeouts (default 180 s), one retry on transient network errors, explicit error text on failure.

### 3.3 Scoring (transparent, not predictive)

```
composite = 0.25*hook + 0.20*emotion + 0.20*standalone
          + 0.15*value + 0.10*story + 0.10*pacing
```
Each dimension 0–100. LLM supplies raw judgements (`scores` in JSON); the ranker clamps and recomputes the weighted composite itself so the model cannot smuggle in an arbitrary total. Penalties:
- duration outside [min,max] → −25 (or reject if > 2× max)
- starts mid-sentence → −12
- ends mid-sentence → −12
- overlap with a higher-ranked clip > 55% → drop
- near-duplicate transcript (Jaccard > 0.82) → drop
- missing hook/title → −5

### 3.4 Face-aware reframe

1. Sample frames at `REFRAME_SAMPLE_FPS` (default 1.5) inside the clip window.
2. Detect faces with MediaPipe Face Detection (short-range) if importable; otherwise OpenCV Haar frontal cascade; otherwise center crop.
3. Keep the largest face per frame, filter detections < 4% of frame area, smooth x with a 5-frame median.
4. Cluster x positions into 1 or 2 speakers using a gap threshold (≥ 22% of width).
5. Single speaker → keyframed crop expression `crop=w=ih*9/16:h=ih:x='<piecewise linear>'`.
6. Two speakers and `layout=auto|split` → stacked panels (top = speaker A crop, bottom = speaker B crop), each 1080×960, `vstack`.
7. No detections → centered crop (safe fallback) with a logged warning.
8. `zoom` option adds `scale` + slow `zoompan`-free scale expression (`scale=w='iw*(1+0.03*t/D)'`) before crop; kept subtle.

The generated crop x expression is a nested piecewise-linear `if()` chain over up to 24 keyframes, which libavfilter evaluates per frame — smooth tracking without a separate tracking pass.

### 3.5 Mood detection

Runs once per analysis job, after ranking, in the same worker lane. It reuses the
already-loaded LLM provider, so no second model is loaded on a 4 GB GPU.

1. One batched request contains every candidate clip as `[clip_id] start–end` plus
   its transcript excerpt, capped to keep the prompt inside `OLLAMA_NUM_CTX`.
2. The system prompt (`MOOD_SYSTEM_PROMPT`, versioned) defines eight moods and asks
   for structured JSON per clip: `mood`, `secondary_mood`, `confidence`,
   `recommended_style`, `emphasis_words`, `emphasis_phrases`, `animation`,
   `palette`, `reason`.
3. `app/schemas/mood.py` validates every field. Unknown moods map to the closest
   known mood, palettes must be valid hex with readable contrast (otherwise the
   designed palette is used), `recommended_style` must be a known caption preset,
   and emphasis lists are trimmed and deduplicated.
4. An LLM `animation: none` is treated as "use the mood's designed animation", so a
   detection can never silently disable animation. An explicit `caption_animation`
   in render settings still wins.
5. The result is fingerprinted against the transcript and cached in
   `Clip.mood_json`; unchanged clips are never re-analysed. `POST
   /api/clips/{id}/mood` re-detects on demand (forced).
6. If Ollama is unavailable, times out or returns malformed JSON, a deterministic
   heuristic (`mood_detector.heuristic_mood`) assigns a mood from punctuation,
   sentence length, questions, exclamations and emphasis cues. Mood failure never
   fails the analysis or the render.
7. `MOOD_MODEL` optionally names a dedicated installed model (e.g. `qwen3:4b`); it
   is health-checked once and silently ignored when missing, falling back to the
   default provider.

### 3.6 Captions

- Input: word-level timestamps (fallback: evenly distributed within segment).
- **Style resolution order:** explicit manual overrides (`custom_caption_style=true`)
  → mood preset + validated palette → caption preset → defaults. Typography
  overrides are ignored unless the caller opted in, so the default render payload
  cannot erase a preset or mood package.
- **Mood presets** (`MOOD_PRESETS` in `subtitle_generator.py`) each own font,
  weight, size, uppercase, spacing, text/accent/emphasis/outline colours, outline
  width, shadow, position, `margin_v`, `max_words`, `max_chars`, `word_pop`,
  animation, entrance and exit duration.
- **Animations** are emitted as inline ASS override tags:
  `fade` → `\fad`, `scale` → `\fscx/\fscy` with `\t`, `bounce` → multi-step `\t`
  scale, `slide` → `\move`, `shake` → alternating `\pos` jitter, `pop` →
  `\fscx112\fscy112\t(0,90,...)`. `none` is available as an explicit choice.
- **Reveal modes:** `word` emits one `Dialogue` event per word, drawing the whole
  line with words `0..i` highlighted; `sentence` emits the full line once and
  progressively recolours each spoken word. Both are robust across libass
  versions (no karaoke-tag quirks).
- **Grouping:** per-mood `max_words`/`max_chars`; breaks at punctuation and pauses
  > 0.45 s; sentences are never split mid-word.
- **Aspect-aware ASS:** `PlayResX/PlayResY` follow the requested canvas
  (1080×1920, 1920×1080, 1080×1080). Font size, outline, shadow and margins are
  rescaled so the same mood package stays readable and inside safe margins on
  every canvas.
- Burned via `ass=filename=...:fontsdir=...`; `captions_enabled=false` drops the
  filter entirely.

### 3.7 Render pipeline

```
ffmpeg -y -ss <start> -t <dur> -i <source>
  -filter_complex
    "[0:v]crop/scale,unsharp?,fps,ass,format=yuv420p[v];
     [0:a]loudnorm=I=-16:TP=-1.5:LRA=11[a]"
  -map [v] -map [a]
  -c:v libx264 -preset medium -crf 18 -profile:v high -level 4.1
  -c:a aac -b:a 256k -ar 48000 -movflags +faststart
  -t <dur> <output>
```

- Canvases: `9:16` → 1080×1920, `16:9` → 1920×1080, `1:1` → 1080×1080
  (`ASPECT_DIMENSIONS`). Reframe, ASS layout, verification and thumbnail size all
  derive from the chosen canvas.
- Quality defaults are tuned for 1080-class output: `medium`/CRF 18 (visually
  transparent) and 256 kbps AAC. Configurable via `RENDER_PRESET`, `RENDER_CRF`
  and `RENDER_AUDIO_BITRATE`.
- A 9:16 crop from a 720p landscape source only contains 405×720 real pixels, so it
  must be upscaled. When the upscale factor is ≥ 1.25 the chain adds a mild
  `unsharp=5:5:0.4` to offset softness (`RENDER_SHARPEN=0` disables it). Importing
  a 1440p/2160p source avoids the upscale almost entirely.
- The output frame rate is capped at `RENDER_FPS` (30) but keeps a lower source
  rate (e.g. 24 fps stays 24) so no duplicate frames are invented.
- Full-range sources (`yuvj420p`, common for phone/screen recordings) are converted
  to limited-range `yuv420p` (`in_range=auto:out_range=limited`, `-color_range tv`)
  so platform re-encodes keep the original contrast.
- URL imports ask yt-dlp for `bv*+ba/b` sorted by resolution then fps, instead of
  MP4-only formats. SDR is preferred because the renderer does not tone-map HDR.
  `DOWNLOAD_MAX_HEIGHT` (default 2160) bounds the download; `MAX_UPLOAD_MB` still
  applies.
- Source previews in Review/Editor are cached H.264 at up to `PREVIEW_MAX_WIDTH`
  (1080) / CRF 22 and are never upscaled.
- If the source has no audio stream, a silent `anullsrc` track is generated so the
  MP4 is always platform-valid (logged, not silent).
- Music: second input, `volume=0.12`, `amix=duration=first`, optional
  `sidechaincompress` ducking.
- Disk preflight: `check_disk_space()` requires the render estimate plus
  `DISK_SAFETY_MARGIN_MB` (default 512 MB) and reports the true total in the error.
- Verification: ffprobe → expected canvas (e.g. 1080×1920 or 1920×1080), video
  codec h264, audio aac, |duration−requested| ≤ max(0.6 s, 3%), size > 10 KB.
  Failure → clip `FAILED` with the stderr tail.
- Thumbnail: frame at 15% of duration, scaled to the canvas aspect.
- The exact command is stored on the clip for reproducibility.

---

## 4. API contract (summary)

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/projects` | create project shell |
| GET | `/api/projects` | list with counts + latest job |
| GET | `/api/projects/{id}` | project + transcript summary + clips |
| DELETE | `/api/projects/{id}` | removes DB rows + owned files |
| POST | `/api/projects/{id}/upload` | multipart, streaming to disk, validates ext/size |
| POST | `/api/projects/{id}/source-url` | yt-dlp ingest (authorized content only) |
| POST | `/api/projects/{id}/analyze` | idempotent queueing, 409 if active job |
| GET | `/api/projects/{id}/clips` | filter by status |
| GET | `/api/projects/{id}/transcript` | segments + words |
| POST | `/api/projects/{id}/render-approved` | queues render job |
| GET | `/api/jobs/{id}` | status/stage/progress/logs |
| POST | `/api/jobs/{id}/retry` | re-queues failed/cancelled |
| POST | `/api/jobs/{id}/cancel` | sets cancel flag |
| GET | `/api/jobs?project_id=` | job history |
| GET | `/api/clips/{id}` | detail |
| PATCH | `/api/clips/{id}` | title, start, end, category, render settings |
| POST | `/api/clips/{id}/approve` / `reject` | status transition |
| POST | `/api/clips/{id}/render` | per-clip render job (accepts mood/caption/aspect settings) |
| POST | `/api/clips/{id}/mood` | re-detect mood (`{"force": true}`), returns updated clip |
| GET | `/api/clips/{id}/preview` | Range-capable source segment stream |
| GET | `/api/clips/{id}/video` | Range-capable rendered MP4 |
| GET | `/api/clips/{id}/thumbnail` | JPEG |
| GET | `/api/exports` | all completed clips |
| GET | `/api/exports/{clip_id}` | file metadata |
| GET | `/api/exports/{clip_id}/download` | attachment |
| GET | `/api/exports/bundle.zip?project_id=` | ZIP |
| GET | `/api/system/capabilities` | ffmpeg/whisper/ollama status, moods, animations, aspect ratios, fonts + setup hints |
| GET | `/health` | liveness |

Errors use `{"error": {"code","message","detail","hint"}}` with 4xx/5xx.

---

## 5. Frontend architecture

```
frontend/src/
  main.tsx, App.tsx (router + layout)
  lib/api.ts            # typed fetch client, error normalization
  lib/format.ts         # timecode, bytes, relative time
  lib/types.ts          # API types mirroring Pydantic schemas
  lib/queries.ts        # TanStack Query hooks + polling intervals
  lib/status.ts         # status tones, mood metadata, animation/preset names
  components/ui.tsx     # Button, Card, Badge, Input, Select, Slider,
                        # Progress, Dialog, Tabs, Tooltip, Toast, Skeleton
  components/           # AppShell, ProjectCard, JobCard, ScoreBreakdown,
                        # VideoPreview, CaptionOverlay, StatusBadges, Toasts
  pages/
    DashboardPage.tsx
    NewProjectPage.tsx
    ProcessingPage.tsx
    ReviewPage.tsx
    EditorPage.tsx
    ExportsPage.tsx
```

State: local component state + TanStack Query. No global store needed; the server is
the source of truth. Polling intervals: 1.5 s on processing, 2.5 s on dashboards.

`CaptionOverlay.tsx` mirrors the backend mood presets and palettes so the Editor's
live preview uses the same font sizing, position, colours and animation as the
burned ASS. It also accepts a manual mood id and falls back to the designed palette
when no detected palette is attached.

Routing:
- `/` dashboard
- `/new` new project
- `/processing` and `/processing/:projectId`
- `/review` and `/review/:projectId`
- `/editor` and `/editor/:clipId`
- `/exports`

The Review Studio is a three-pane layout: clip rail (left), player + timeline + transcript (center), inspector (right). On mobile it collapses to a single column with tabbed panes. The Editor adds a mood panel (auto/manual/off, re-detect), animation and reveal selectors, aspect-ratio switch and a live `CaptionOverlay` preview.

---

## 6. Configuration

`.env` (backend):
```
CLIPFORGE_ENV=development
DATABASE_URL=sqlite:///./storage/clipforge.db
STORAGE_ROOT=./storage
MAX_UPLOAD_MB=4096
DISK_SAFETY_MARGIN_MB=512
MAX_VIDEO_DURATION_SEC=14400
ALLOWED_EXTENSIONS=.mp4,.mov,.mkv,.webm,.avi,.m4v,.mpg,.mpeg,.ts
FFMPEG_BINARY=ffmpeg
FFPROBE_BINARY=ffprobe
WHISPER_MODEL=small
WHISPER_DEVICE=auto
WHISPER_COMPUTE_TYPE=auto
WHISPER_BEAM_SIZE=5
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:3b
OLLAMA_FALLBACK_MODEL=qwen3:0.6b
LLM_FALLBACK_ON_TIMEOUT=true
OLLAMA_NUM_CTX=4096
OLLAMA_NUM_GPU=-1
LLM_TIMEOUT_SEC=420
LLM_MAX_TOKENS=1600
LLM_TEMPERATURE=0.35
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4o-mini
MOOD_DETECTION_ENABLED=true
MOOD_MODEL=
TARGET_CLIP_MIN_SEC=20
TARGET_CLIP_MAX_SEC=60
MAX_CANDIDATES=12
CAPTION_FONT=Arial
RENDER_WORKERS=1
RENDER_CRF=18
RENDER_PRESET=medium
RENDER_AUDIO_BITRATE=256k
RENDER_SHARPEN=0.4
PREVIEW_MAX_WIDTH=1080
PREVIEW_CRF=22
DOWNLOAD_MAX_HEIGHT=2160
CORS_ORIGINS=http://localhost:5173
```

Frontend: `VITE_API_BASE_URL` (leave unset to use the Vite proxy to `http://127.0.0.1:8000`).

### 6.1 Automatic LLM degradation

A chunk request that times out or fails with an Ollama memory error is retried once
with `OLLAMA_FALLBACK_MODEL` (default `qwen3:0.6b`). The fallback provider is reused
for the remaining chunks, and the repair pass uses it too. If the fallback also fails,
the original error is surfaced so the job hint still points at the real problem.
Non-retryable failures (invalid JSON, empty response, HTTP 404 for a missing model)
are never retried and never masked.


## 7. Hardware strategy (RTX 2050 4 GB / 16 GB RAM)

- Whisper `small` int8_float16 on GPU (~500 MB) or `small` int8 on CPU (~1 GB RAM). `base` preset for weak machines.
- LLM: a 7B q4 model does not fully fit 4 GB, so Ollama offloads layers to CPU and can time out. Default is `qwen2.5:3b`; `qwen3:0.6b` is the automatic fallback. Never run whisper and LLM concurrently (single worker lane enforces this; the Whisper model is unloaded after transcription).
- Rendering: `libx264 medium`, CRF 18, 30 fps cap, single render worker. 1080×1920 is CPU-encode friendly; use `RENDER_PRESET=veryfast` if encode time matters more than size.
- Frame sampling at 1.5 fps for face detection keeps OpenCV/MediaPipe memory low.
- Mood detection reuses the already-loaded LLM with one batched call after ranking, so it adds no model and no concurrent VRAM load. `MOOD_MODEL` is optional and health-checked before use.
- Long videos: audio extracted to 16 kHz mono WAV (≈115 MB/hour), transcript chunked, candidate cap enforced.
- Observed on the target machine: `qwen2.5:7b` on CPU exceeded 300 s per chunk and once exhausted memory, which is why the 3B default and automatic fallback exist. Ollama's GPU discovery on this box reported CPU-only (`size_vram: 0`) despite the RTX 2050, so the CPU path is the supported baseline.


## 8. Security and reliability

- Upload filenames sanitized; all resolved paths checked with `Path.is_relative_to(STORAGE_ROOT)`.
- URL ingest restricted to http/https, rejects localhost/private ranges (SSRF guard), and is labelled "authorized content only".
- File size streamed to disk with a hard cap; partial files removed on failure.
- Disk space preflight (`shutil.disk_usage`) before upload/render, with a configurable `DISK_SAFETY_MARGIN_MB` headroom and an error that reports the real requirement.
- FFmpeg invoked via argument lists (never `shell=True`), with timeouts and captured stderr tails.
- SQLite WAL + `check_same_thread=False`, short transactions.
- All failures persisted on job/clip with actionable hints.
- Logs: structured console + per-job JSONL log in `storage/logs/jobs/{job_id}.log`.

## 9. Testing

- `test_clip_ranker.py`: weights sum, clamping, duration penalties, overlap/dedupe, boundary snapping.
- `test_timestamps.py`: timecode parse/format, segment snapping, chunk overlap math, ASS time format.
- `test_subtitles.py`: grouping, highlight events, escaping, preset differences.
- `test_pipeline_integration.py`: ffmpeg-generated synthetic video with tone/silence → probe → audio extract → rank → render → `ffprobe` verification, with a stub LLM.
- `test_api.py`: project CRUD, upload validation, clip status transitions, export download.
- `test_llm_fallback.py`: timeout/OOM fallback selection, fallback reuse, disabled fallback, and original-error propagation.
- `test_mood.py`: mood enum/validation, palette and animation coercion, heuristic fallback, cache freshness, dedicated-model fallback.
- `test_caption_moods.py`: mood presets, reveal modes, aspect-aware ASS, caption toggle, and preset/mood/manual precedence.
- `test_render_quality.py`: download and encode defaults, aspect canvases, caption toggle, disk-space preflight.

## 10. Verified end-to-end run (this machine)

Executed with `python scripts/e2e_smoke.py --video ..\assets\demo_speech.mp4 --timeout 2400`
against the real stack on 2026-11-12. Report: `assets/e2e_report.json` (`ok: true`).

| Step | Result |
| --- | --- |
| Source | `demo_speech.mp4`, 90.46 s, 1280×720, 30 fps, H.264/AAC |
| Upload + probe | accepted, metadata persisted |
| Transcription | CUDA attempt failed (`cublas64_12.dll`), automatic CPU int8 retry; 25 segments / 189 words / `en`; Whisper unloaded afterwards |
| Detection | Ollama `qwen2.5:3b`, one chunk, 178 s generation, 1 ranked candidate (4 raw proposals, 3 dropped by the duration/dedupe filters) |
| Clip | "Consistency Beats Intensity", 12.22–46.47 s, composite 95.4, category `motivation` |
| Review | approved through `POST /api/clips/{id}/approve` |
| Render | MediaPipe face tracking (100% of sampled frames), single 9:16 crop, ASS word-highlight captions, 21.8 s encode |
| Mood | `qwen2.5:3b` detected `inspirational` (0.94), emphasis words/phrases, palette and `slide` animation; persisted on `Clip.mood_json` |
| Verification | `ffprobe`: 1080×1920, H.264 + AAC, 34.27 s, 4.67 MB |
| Delivery | MP4 download, preview (2.78 MB), thumbnail (57.6 KB), ZIP bundle (4.67 MB) all served with HTTP 200 |
| UI | all six routes rendered headlessly against this project with real data and no error boundary |

### Mood render verification (2026-11-13)

The same clip (`clip_cc17a34bf566479f92a195c2`) was rendered again after the mood
feature landed:

| Render | ASS | ffprobe |
| --- | --- | --- |
| 9:16, word reveal | `PlayRes 1080×1920`, Verdana 60, 4 px outline, `\move` slide 200 ms, 140 ms exit, emphasis bold + palette accent | 1080×1920, H.264/AAC, 30 fps, 34.27 s, 7.7 MB |
| 16:9, sentence reveal | `PlayRes 1920×1080`, font 42, outline 2.8, margin 169, full line with progressive word highlighting | 1920×1080, H.264/AAC, 30 fps, 34.27 s, 5.3 MB |

Both passed the worker's `ffprobe` verification and were marked `COMPLETED`.

Observed timing on CPU-only inference: transcription ~42 s for 90 s of speech; detection ~3 min
for one chunk with `qwen2.5:3b`; render ~22 s for a 34 s vertical clip. The 7B model exceeded the
chunk timeout on this hardware, which is why the 3B default and automatic fallback exist.

