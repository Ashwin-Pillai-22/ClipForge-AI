<div align="center"><h1>ClipForge AI 🎞️</h1></div>

A fully local, end-to-end AI video clipping studio. Upload a long video (or import a URL you own the rights to), get a real word-level transcript, let a local LLM propose ranked short-form moments with transparent scores, then render polished 9:16, 16:9 or 1:1 clips with face-aware reframing and animated, mood-aware word-highlight captions.

Everything runs on your machine: **no cloud APIs, no fake progress, no simulated AI**. Whisper, Ollama, FFmpeg, MediaPipe and PySceneDetect do the real work, and every rendered file is verified with `ffprobe` before it is marked complete.

---

## What it does

| Stage | Implementation |
| --- | --- |
| Ingest | Drag-and-drop upload (validated extension + size) or authorized URL import via `yt-dlp` with an SSRF guard |
| Probe | `ffprobe` reads duration, resolution, fps, codecs, audio presence; rejects unsupported/too-long media |
| Audio | FFmpeg extracts 16 kHz mono WAV for transcription |
| Transcript | `faster-whisper` with word timestamps, language detection, and automatic CUDA → CPU `int8` fallback |
| Scene detection | `PySceneDetect` content-aware boundaries used as cut candidates |
| Clip detection | Local LLM (Ollama by default, OpenAI-compatible optional) over overlapping transcript chunks, strict JSON schema + one repair attempt |
| Ranking | Deterministic weighted score, with the LLM supplying per-dimension estimates that the ranker clamps and blends |
| Review | Approve / reject / batch operations / edit title, hook, description, category, trim points |
| Render | FFmpeg H.264/AAC at 1080×1920, 1920×1080 or 1080×1080, face-aware crop, mood-aware ASS word-highlight captions, loudness normalization, optional music bed and zoom |
| Verify | `ffprobe` confirms the requested canvas, `h264`/`aac`, expected duration, non-trivial file size |
| Auto edit & upload | Opt-in global defaults turn new detected/live clips into captioned, facecam-framed, enhanced MP4s and optionally queue them to YouTube with encrypted OAuth, resumable uploads and duplicate protection |
| Export | MP4 download, preview, thumbnail, caption file, per-clip regenerate, project ZIP bundle |

### Clip scoring (transparent, not a black box)

The composite score is an editorial estimate with fixed weights:

| Dimension | Weight | Meaning |
| --- | --- | --- |
| Hook | 25% | Does the first 3 seconds stop the scroll? |
| Emotion | 20% | Feeling, stakes, personality |
| Standalone | 20% | Understandable with no outside context |
| Value | 15% | Useful insight, story or takeaway |
| Story | 10% | Setup → turn → payoff arc |
| Pacing | 10% | Tight, no dead air |

The LLM proposes each dimension; `app/services/clip_ranker.py` clamps values, blends in transcript-derived signals (speech density, sentence completeness, filler ratio) and owns the final composite. The UI shows the exact weights and weighted contributions for every clip.

### Mood-aware captions

Each clip is also read for emotional tone. One batched LLM call (the same Ollama model, no extra load) returns a validated mood package:

```json
{
  "mood": "inspirational",
  "secondary_mood": null,
  "confidence": 0.94,
  "recommended_style": "minimal",
  "emphasis_words": ["terrible", "nobody", "changed"],
  "emphasis_phrases": ["started editing videos", "improvement every week"],
  "animation": "slide",
  "palette": { "text": "#FFFFFF", "accent": "#34D399", "outline": "#052E1B", "emphasis": "#A7F3D0" },
  "reason": "Focus on the lesson learned and the improvement over time."
}
```

- **Eight moods** — exciting, funny, dramatic, inspirational, educational, angry, sad, conversational. The detector reads context, not a keyword list.
- **Every mood owns a full preset** — font, weight, size, colours, stroke, shadow, position, max words/chars, animation type, entrance/exit duration and highlight behaviour. Palettes returned by the LLM are validated (hex only, contrast-checked) and used as an accent override; malformed values fall back to the designed palette.
- **Seven animations** — `fade`, `scale`, `bounce`, `slide`, `shake`, `pop` (plus `none`), emitted as inline ASS tags with matching CSS/Framer Motion in the live preview.
- **Word or sentence reveal** — word mode grows the line word by word; sentence mode shows the full line and progressively lights up each word as it is spoken.
- **Emphasis highlighting** — words and phrases the detector marked as important get the mood's emphasis colour and bold weight.
- **Aspect-aware layout** — the same mood package is rescaled for 9:16 (1080×1920), 16:9 (1920×1080) and 1:1 (1080×1080), with safe margins and line lengths adjusted per canvas.
- **No single point of failure** — if Ollama is down, times out or returns malformed JSON, a deterministic heuristic picks a mood and the render still happens. Mood detection never fails an analysis or a render.

**Style precedence** is explicit: manual overrides (`custom_caption_style=true`) → mood preset/palette → caption preset → defaults. Selecting a caption preset switches mood styling off so the preset applies exactly as designed; editing any typography or colour control switches to manual override. The Editor exposes auto/manual/off mood mode, re-detect, animation, reveal mode, aspect ratio, captions and emphasis toggles, with a live preview that follows the same palette and animation.

**Preview fidelity.** The editor controls, the live preview and the burned ASS file all resolve the same effective style. Caption size, stroke and vertical margins are expressed relative to the output canvas, so a 60 px caption occupies the same share of the frame at 300 px and at 1080 px wide. **Maximize** enters fullscreen on the preview stage (video plus caption overlay), keeps the selected aspect ratio letterboxed and centered, and never remounts the player, so playback position and animation state survive the transition.

---

## Requirements

- **Windows 10/11** (Linux/macOS work too; the commands below use PowerShell)
- **Python 3.11–3.13** (verified on 3.13)
- **Node.js 20+** and npm (verified on Node 26)
- **FFmpeg + FFprobe** on `PATH`
- **Ollama** running locally with at least one chat model
- ~6 GB free disk for models + storage (more for long videos)

Tested hardware target: **RTX 2050 4 GB VRAM / 16 GB RAM**. The pipeline is designed to stay reliable on CPU when GPU acceleration is unavailable.

### 1. Install FFmpeg (Windows)

```powershell
winget install --id Gyan.FFmpeg -e
# or: choco install ffmpeg-full -y
```

Open a new terminal and verify:

```powershell
ffmpeg -version
ffprobe -version
```

If you prefer not to use `PATH`, point the backend at explicit binaries in `backend/.env`:

```env
FFMPEG_BINARY=C:/ffmpeg/bin/ffmpeg.exe
FFPROBE_BINARY=C:/ffmpeg/bin/ffprobe.exe
```

### 2. Install Ollama and a model

Install from <https://ollama.com/download>, then:

```powershell
ollama serve            # usually already running as a background service
ollama pull qwen2.5:3b  # ~1.9 GB, default for 4 GB VRAM / 16 GB RAM
ollama pull qwen3:0.6b  # ~522 MB, automatic fallback if the primary times out
```

`qwen2.5:3b` is the default because 7B models can exhaust RAM/time on CPU-only inference. If you have more headroom:

```env
OLLAMA_MODEL=qwen2.5:7b
```

The backend never loads Whisper and the LLM at the same time: the Whisper model is unloaded after transcription and again in the job's `finally` block before detection starts.

---

## Setup

```powershell
# from the repository root
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

```powershell
cd ..\frontend
npm install
```

No `.env` is required to start: defaults already target `qwen2.5:3b`, CPU-safe context size, and `./storage` under `backend/`.

### Run both apps

Terminal 1 — backend:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Terminal 2 — frontend:

```powershell
cd frontend
npm run dev
```

Open <http://localhost:5173>. Vite proxies `/api` and `/health` to `http://127.0.0.1:8000`.

Useful endpoints while developing:

- `GET /health` — liveness plus DB/worker state
- `GET /api/system/capabilities` — real Whisper device, CUDA availability, LLM health/model, FFmpeg, fonts
- `GET /docs` — interactive OpenAPI docs

---

## The screens

1. **Dashboard** — project library, aggregate stats, active jobs, resume links.
2. **New Project** — upload or URL, title, target clip length, clip count, style, language, free-form editorial brief, scene detection toggle, and an optional **Auto process & publish** toggle.
3. **Processing** — live job state and real progress, stage timeline, transcript viewer with timestamps, cancel/retry.
4. **Auto process & publish** — optional one-pass runs: clip generation, animated captions, rendering, per-clip metadata, validation, approval, publishing, with per-clip stage status and a final summary.
5. **Clip Review Studio** — ranked suggestions with score breakdowns and reasons, filters, approve/reject, batch approve, edit, send to render.
6. **Video Editor** — trim, mood mode (auto/manual/off) with re-detect, caption preset/font/size/position/colors, animation, word vs sentence reveal, aspect ratio (9:16 / 16:9 / 1:1), reframe mode, gaming facecam layouts, audio normalization, music, zoom; live mood-aware caption preview.
7. **Exports** — rendered library with inline preview, MP4 download, caption download, copy path, regenerate, project ZIP bundle, and **Publish**.
8. **Publishing** — per-clip YouTube/Instagram job history with live progress, independent platform outcomes, published URLs, retry and cancel.
9. **Settings** — Connected Accounts for YouTube and Instagram, token health, OAuth setup guidance, **Auto Edit & Upload** defaults (presets, format, visibility, public-publish gate), and environment checks.
10. **Clip from live** — connect a YouTube Live, Twitch or direct HLS URL, watch the live dashboard, monitor chat, and capture auto or manual clips into a separate **Live Clips** library.
11. **Live Clips** — every live capture with preview, download, rename, delete, editor/captions, render and publish.

Job states are persisted and real: `UPLOADED → QUEUED → ANALYZING → TRANSCRIBING → DETECTING_CLIPS → RANKING_CLIPS → RENDERING → COMPLETED`, plus `FAILED` and `CANCELLED`. Progress percentages come from actual work units (segments transcribed, chunks analyzed, frames encoded), never a timer.

### Gaming facecam layouts

Gameplay recordings with an embedded webcam can be reframed three ways, chosen on the **Processing** page or per clip in the **Editor**:

| Layout | Result |
| --- | --- |
| **Gameplay + Facecam** | Crops gameplay to the largest area that excludes the webcam, then overlays the extracted webcam (corner or custom position, adjustable size). |
| **Gameplay Only** | The same gameplay crop with the webcam removed. |
| **Facecam Only** | Reframes just the webcam region to fill the output canvas. |

Detection samples the source, clusters persistent faces, and expands the face box into a panel. It does **not** assume a corner: the region comes from where the face actually is. The panel is a starting box, not a verdict — drag the region directly on the frame, reposition/resize the overlay, or pick another detected region. The live preview redraws immediately from a single decoded frame; the renderer consumes the same pixel rectangles, so the preview matches the MP4.

Videos without a facecam are untouched: detection is non-fatal, cached by source fingerprint, and the default stays on the existing auto-reframe path. If a detected face-like region would leave almost no gameplay (a talking head or a false positive), the default also stays on auto-reframe; choose a layout manually if it is a real facecam. Manual region selection always works even when OpenCV/MediaPipe is unavailable.

### Clipping live streams

**Clip from live** connects to a public live stream, buffers the last ~2 minutes locally, monitors chat, and saves detected or manual moments as clips. Capture runs in the backend, so closing the browser tab does not stop it. Stopping or disconnecting a session never deletes saved clips.

| Platform | Video | Chat | Requirements |
| --- | --- | --- | --- |
| YouTube Live | Live HLS resolved with `yt-dlp`, captured with FFmpeg | Official Data API `liveChatMessages.list` | A connected YouTube account with `youtube.readonly` (Settings → Connected accounts). Video capture also works without chat. |
| Twitch | Public HLS | Anonymous read-only IRC | None. Public channels only. |
| Direct HLS (`.m3u8`) | The manifest itself | Not available | None. Manual clipping works; automatic detection is disabled. |

Only public streams and manifests you are authorized to process are supported. DRM-protected, private, members-only and paid streams are never bypassed; the session fails with a clear error instead.

**How detection works.** Chat is bucketed every two seconds. ChatPulse combines message velocity (40%), reaction-keyword density (30%), unique participants (20%) and emoji/emote density (10%). A moment qualifies only when velocity is elevated **and** at least two signals fire, which prevents a single spammer or an emote wall from creating clips. Defaults: 40s pre-event, 10s post-event, minimum score 65, sensitivity 0.5. The defaults produce ~50s clips.

**Duplicate and completeness guards.** Spikes within the merge window are combined, a cooldown suppresses follow-up spikes, processed timestamps are tracked per session, and overlapping auto/manual ranges are rejected. A clip is only generated after the post-event footage exists in the buffer; the API returns `LIVE_BUFFER_TOO_SHORT` rather than silently producing a truncated clip.

**Manual clips.** The dashboard captures the last 30/40/60/90 seconds or a custom duration, ending at the newest complete segment.

**Reuse, not a second pipeline.** Each live clip creates a hidden project (`source_type="live"`) plus a regular clip row, so the existing editor, facecam layouts, captions, render settings and publishing jobs apply unchanged. Live clip preparation (probe, thumbnail, audio, Whisper transcript, mood) runs as a `live_clip` job in the existing single worker lane. Hidden live projects stay out of the normal project list and stats, but rendered live clips appear in Exports with a **Live** badge and are included in export bundles.

**Storage and cleanup.** Segments live in `storage/live/buffer/{session_id}` and are pruned after the rolling window; generated files live in `storage/live/clips/{live_clip_id}` and are never touched by buffer cleanup. A per-session directory keeps concurrent streams isolated. If FFmpeg restarts, segment numbering and per-launch CSV lists continue so pre-drop footage keeps its timestamps.

**Limitations.**
- YouTube chat polling is quota-billed. At the default 5s interval, very long streams can exhaust the daily Data API quota; detection stops while video capture continues. Raise `LIVE_YOUTUBE_CHAT_POLL_SEC` to reduce usage.
- Direct HLS preview uses the browser's native HLS support. Browsers without it show the platform thumbnail instead; capture, clipping and publishing are unaffected.
- Twitch ads and YouTube mid-rolls are part of the captured footage and are not removed.
- Live clips are captured from the live edge of the buffer. Seeking backwards is limited to the current buffer window (default 120s).

Live settings are documented in `backend/.env.example` (`LIVE_SEGMENT_SEC`, `LIVE_BUFFER_SECONDS`, `LIVE_PRE_EVENT_SEC`, `LIVE_POST_EVENT_SEC`, `LIVE_MIN_VIRAL_SCORE`, `LIVE_SENSITIVITY`, `LIVE_MAX_SESSIONS`, `LIVE_YOUTUBE_CHAT_POLL_SEC`, and related timing/cleanup knobs).

---

## Publishing to YouTube and Instagram

Rendered clips can be published as **YouTube Shorts** and/or **Instagram Reels** from the Editor or Exports page. The two platforms run as independent background jobs, so one can succeed while the other fails. A clip is only marked **Published** after the platform API returns an id; no upload is simulated.

### Connect accounts

1. Copy `backend/.env.example` to `backend/.env`.
2. Set `APP_SECRET_KEY` to a long random string. OAuth tokens are encrypted with Fernet before they are stored; they are never returned to the browser.
3. For YouTube, create a **Google Cloud OAuth 2.0 Web client**:
   - Enable **YouTube Data API v3**.
   - Add the redirect URI shown in **Settings → Connected accounts** (default `http://localhost:8000/api/accounts/youtube/callback`, or `PUBLIC_BASE_URL/api/accounts/youtube/callback`).
   - Set `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`.
   - Scopes used: `youtube.upload` and `youtube.readonly`.
4. For Instagram, create a **Meta app with Instagram Login**:
   - Add the **Instagram API** product with `instagram_business_basic` and `instagram_business_content_publish`.
   - Register the redirect URI shown in Settings (default `http://localhost:8000/api/accounts/instagram/callback`).
   - Set `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET`.
   - The Instagram account must be **Creator** or **Business**. Personal accounts cannot publish through the API.
5. Restart the backend, open **Settings**, and connect each platform.

### Public media URL for Instagram

Instagram downloads the rendered MP4 itself. Set `PUBLIC_BASE_URL` to a public **HTTPS** origin that reaches this backend:

```env
PUBLIC_BASE_URL=https://your-tunnel.ngrok-free.app
```

The app serves the file through an expiring HMAC-signed URL (`MEDIA_URL_TTL_SEC`, default 1 hour). There is no localhost fallback: if `PUBLIC_BASE_URL` is not HTTPS, Instagram publishing fails with an actionable error instead of pretending to upload.

### Publishing variables

| Variable | Default | Notes |
| --- | --- | --- |
| `PUBLIC_BASE_URL` | *(empty)* | Required for Instagram; public HTTPS origin of the backend |
| `BACKEND_BASE_URL` | `http://localhost:8000` | Fallback OAuth callback origin |
| `FRONTEND_BASE_URL` | `http://localhost:5173` | Where OAuth callbacks redirect the browser |
| `APP_SECRET_KEY` | *(generated)* | Encrypts tokens and signs media URLs; changing it invalidates connections |
| `TOKEN_ENCRYPTION_KEY` | *(empty)* | Optional explicit Fernet key for token encryption |
| `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` | *(empty)* | Google OAuth client |
| `YOUTUBE_REDIRECT_URI` | *(derived)* | Optional override; must match Google Console exactly |
| `YOUTUBE_PRIVACY_DEFAULT` | `private` | `private`, `unlisted`, or `public` |
| `YOUTUBE_UPLOAD_CHUNK_BYTES` | `8388608` | Resumable upload chunk size (multiple of 256 KiB) |
| `YOUTUBE_UPLOAD_MAX_RETRIES` | `5` | In-process retries for one chunk before the job is rescheduled |
| `YOUTUBE_UPLOAD_RETRY_BASE_SEC` | `1.5` | Initial equal-jitter backoff for transient upload errors |
| `YOUTUBE_UPLOAD_RETRY_MAX_SEC` | `30` | Backoff cap; `Retry-After` from Google is always honoured |
| `YOUTUBE_UPLOAD_TIMEOUT_SEC` | `120` | Read/write timeout for upload requests |
| `YOUTUBE_UPLOAD_CONNECT_TIMEOUT_SEC` | `15` | Connection timeout for upload requests |
| `INSTAGRAM_APP_ID` / `INSTAGRAM_APP_SECRET` | *(empty)* | Meta app with Instagram Login |
| `INSTAGRAM_REDIRECT_URI` | *(derived)* | Optional override; must match the Meta app exactly |
| `INSTAGRAM_GRAPH_VERSION` | `v23.0` | Graph API version |
| `INSTAGRAM_MAX_FILE_MB` | `1000` | Reels file-size limit |
| `PUBLISHING_MAX_WORKERS` | `4` | Concurrent platform uploads |
| `PUBLISHING_MAX_ATTEMPTS` | `4` | Retry attempts per job |
| `PUBLISHING_RETRY_BASE_SEC` / `MAX_SEC` | `5` / `300` | Exponential backoff bounds |
| `MEDIA_URL_TTL_SEC` | `3600` | Signed Instagram media URL lifetime |
| `OAUTH_STATE_TTL_SEC` | `600` | Single-use CSRF state lifetime |

### Data and migrations

The new `social_accounts`, `oauth_states`, and `publish_jobs` tables are created automatically by SQLAlchemy `create_all` when the backend starts. Existing databases need no manual migration for this feature; just restart the backend. The only other new filesystem directory is `storage/publish-thumbnails/`, created on startup.

### Publishing safety guarantees

- OAuth `state` values are random, hashed at rest, single-use, platform-bound, and expiring.
- Callback redirects only carry a status and message, never tokens or authorization codes.
- One job row exists per clip + platform + render fingerprint. Retrying reuses it, so a retry cannot upload the same video twice; re-rendering creates a new fingerprint and a new job.
- Public YouTube uploads require an explicit `confirm_public` confirmation in the dialog.
- Upload progress, stage, errors, retry counts, and published URLs are persisted and survive a backend restart. Interrupted jobs are re-queued and resume from the provider's last confirmed offset where supported.
- YouTube thumbnails are optional and best-effort: a thumbnail failure never fails an otherwise successful upload.

---

## Auto process & publish

**New Project → Auto process & publish** is an optional, purely additive workflow. When the toggle is off, nothing changes: the app still creates the project, runs analysis, and sends you to review. When it is on, the same analysis pipeline feeds a durable run that captions, renders, writes metadata, validates, and optionally publishes every selected clip in one pass.

The panel is grouped exactly like the run config:

- **Captions** — enable/disable, preset, animation (word highlight, karaoke, pop-up, static, dynamic emphasis), font, size, text/highlight/background/outline colours, position, background box (none/solid/semi-transparent), outline, shadow, uppercase, plus a live preview. Captions are permanently burned into the MP4.
- **Rendering** — 720p or 1080p, preserve the aspect ratio chosen while clipping (or override it deliberately), MP4/H.264, CRF quality, optional background music and volume, and a "permanently embed captions" switch. 720p scales 9:16 to 720×1280, 16:9 to 1280×720, and 1:1 to 720×720; the default 1080p path is unchanged.
- **YouTube Shorts** — connected account, optional title/description overrides, tags, keywords, visibility, made-for-kids, category, custom thumbnail.
- **Instagram Reels** — connected account, optional caption override, hashtags, mentions, share-to-feed. Collaborators, location tags, trial Reels, and scheduled publishing are **not supported by the Instagram API** and are stated as such in the UI instead of being simulated.
- **Publishing preferences** — save-only (default) or publish automatically, require manual approval (default on), and explicit confirmation for public YouTube uploads (default off).

Pipeline stages are persisted per clip: `PENDING → RENDERING → METADATA → VALIDATION → WAITING_APPROVAL → PUBLISHING → COMPLETED`, with `FAILED`/`CANCELLED` as terminals. Every clip has its own render and publish jobs, so one failure never stops the others. The dashboard shows per-clip channel badges (Captions, Render, Metadata, YouTube, Instagram), progress, errors, previews, and actions to retry, re-render, edit metadata, approve, publish individual clips, or cancel the run.

Metadata is generated from the clip content through the existing metadata service and then mapped to separate YouTube and Instagram payloads. The values are editable per clip before publishing; run-level title/description/caption fields act as optional overrides.

### Auto process endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/projects/{project_id}/auto-process` | Create a run (snapshots existing clips or queues analysis) |
| `GET` | `/api/projects/{project_id}/auto-process` | Latest run for a project |
| `GET` | `/api/auto-process/runs` | List runs (`project_id`, `limit`) |
| `GET` | `/api/auto-process/runs/{run_id}` | Run dashboard payload |
| `POST` | `/api/auto-process/runs/{run_id}/cancel` | Cancel a run and its active jobs |
| `POST` | `/api/auto-process/runs/{run_id}/approve-all` | Approve every waiting clip |
| `POST` | `/api/auto-process/clips/{row_id}/retry` | Retry a failed/cancelled clip |
| `POST` | `/api/auto-process/clips/{row_id}/rerender` | Re-render with the run settings |
| `PUT` | `/api/auto-process/clips/{row_id}/metadata` | Edit YouTube/Instagram metadata |
| `POST` | `/api/auto-process/clips/{row_id}/approve` | Approve one clip |
| `POST` | `/api/auto-process/clips/{row_id}/publish` | Publish selected platforms for one clip |

The `auto_process_runs` and `auto_process_clips` tables are created automatically by `create_all`; existing databases only need a backend restart. Runs survive a restart: the scheduler (`AUTO_PROCESS_POLL_SEC`, default `2.0`) resumes active runs from their persisted stage, reuses the existing render queue, and calls the same `publishing.service.enqueue_publish` used by the manual flow. Idempotency keys still prevent duplicate uploads, tokens never reach the frontend, and an unsupported platform operation surfaces as an error rather than a fake success.

---

## Auto Edit & Upload

**Settings → Auto Edit & Upload** stores one additive JSON preference row (`auto_edit_settings`) instead of adding a second pipeline. It is **off by default**: no clip is edited or uploaded until you enable automatic editing. The saved config also seeds the **New Project → Auto process & publish** panel.

### What you can configure

| Setting | Default | Notes |
| --- | --- | --- |
| Automatic editing | Off | Detected clips and finished live clips are queued automatically. |
| Automatic YouTube uploads | Off | Requires automatic editing and a connected YouTube account. |
| Allow automatic public publishing | Off | Required **in addition to** `Public` visibility. Public visibility alone never authorizes an automatic public upload. |
| Preset | Viral Shorts | `Viral Shorts`, `Gaming`, `Podcast`, `Minimal`, or `Custom`. |
| Output format | 9:16 | 9:16 Shorts or 16:9 standard. Aspect-aware crop/blur keeps the source proportions; nothing is stretched. |
| Destination | Shorts | Metadata convention only; the render aspect ratio remains explicit. |
| Visibility | Private | `Private`, `Unlisted`, or `Public`. |

Presets are small overrides applied to the existing render/caption config:

| Preset | Behaviour |
| --- | --- |
| Viral Shorts | Bold lower-middle captions, dynamic emphasis, conservative dead-air removal, subtle zoom. |
| Gaming | Gameplay-first facecam overlay, word-highlight captions, gaming category. |
| Podcast | Lower-middle karaoke captions, speaker-focused facecam layout, dead-air trimming, regular-video destination. |
| Minimal | Clean captions, no facecam, no zoom, no trimming. |
| Custom | Uses the detailed settings exactly as configured. |

### Editing behaviour

- **Transcription reuse** — the existing transcript is reused when the media path/size/mtime and ASR fingerprint match; there is no second transcriber.
- **Captions** — word-level ASS captions with dynamic word/phrase emphasis, safe lower-middle placement, and subtle pop/bounce animation.
- **Facecam** — only laid out when detection actually finds a region; split-screen/PiP, tracking, cropping and border/rounded-corner styling come from the existing facecam planner. No facecam means no empty overlay.
- **Smart enhancement** — conservative `silencedetect`-based dead-air trimming (with speech guard margins and a 45% maximum), subtle zoom, normalization, limiter and optional music ducking.
- **No stretching** — 9:16 and 16:9 outputs use the existing aspect-aware reframer; 720p/1080p are supported.
- **SEO metadata** — generated title, description, hashtags, tags, category and thumbnail through the existing metadata service, with per-clip overrides before publishing. A relevant display title is generated for both platforms; Instagram stores it for history/previews without sending it to the Reels API.

### Safety and durability

- Enqueueing after analysis or live-clip preparation is DB-only and idempotent; a scheduling failure never fails the producer job.
- One durable `AutoProcessRun` per project/pass and one `AutoProcessClip` per clip isolate failures. Jobs resume after a backend restart and never block live clipping.
- Public automatic uploads require both `Public` visibility and `Allow automatic public publishing`. Legacy `confirm_public` values cannot bypass this gate.
- Original sources and clips are preserved; renders are reused only when the source fingerprint and render settings are unchanged.
- Publishing keeps the existing encrypted OAuth tokens, single-use hashed state, proactive refresh, aligned resumable chunks, `Retry-After`/jittered backoff, quota handling, render-fingerprint idempotency and best-effort thumbnail upload.

Review and Live Clips cards show derived editing statuses; Publishing history shows thumbnails, presets, URLs, errors and per-job retries.

### Auto Edit endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/settings/auto-edit` | Read saved defaults and YouTube connection state |
| `PUT` | `/api/settings/auto-edit` | Partially update defaults (unknown fields rejected) |
| `POST` | `/api/clips/{clip_id}/auto-edit` | Queue one existing clip using saved defaults, or an optional explicit config |

---

## Configuration

Copy `backend/.env.example` to `backend/.env`. The important knobs:

| Variable | Default | Notes |
| --- | --- | --- |
| `OLLAMA_MODEL` | `qwen2.5:3b` | Primary detection model |
| `OLLAMA_FALLBACK_MODEL` | `qwen3:0.6b` | Used automatically after a timeout/OOM |
| `LLM_FALLBACK_ON_TIMEOUT` | `true` | Set `false` to fail fast instead |
| `LLM_TIMEOUT_SEC` | `420` | Per-chunk generation timeout |
| `LLM_MAX_TOKENS` | `1600` | Caps generation length |
| `OLLAMA_NUM_CTX` | `4096` | Smaller KV cache on low-memory machines |
| `OLLAMA_NUM_GPU` | `-1` | `-1` auto, `0` force CPU, N = layer cap |
| `WHISPER_MODEL` | `small` | `base`/`tiny` for speed, `medium` for accuracy |
| `WHISPER_DEVICE` | `auto` | Retries on CPU int8 if CUDA fails, reports the real device |
| `WHISPER_COMPUTE_TYPE` | `auto` | Forced to `int8` on CPU fallback |
| `TARGET_CLIP_MIN_SEC` / `MAX_SEC` | `20` / `60` | Editorial window |
| `MAX_CANDIDATES` | `12` | Upper bound on suggested clips |
| `RENDER_FPS` | `30` | Output cap; sources below 30 fps keep their rate |
| `RENDER_CRF` | `18` | Lower = higher quality (12–32) |
| `RENDER_PRESET` | `medium` | x264 speed/size trade-off |
| `RENDER_AUDIO_BITRATE` | `256k` | AAC audio quality |
| `RENDER_SHARPEN` | `0.4` | Mild sharpening when the crop is upscaled (0 disables) |
| `PREVIEW_MAX_WIDTH` / `PREVIEW_CRF` | `1080` / `22` | Source preview quality (never upscaled) |
| `DOWNLOAD_MAX_HEIGHT` | `2160` | Highest resolution fetched for URL imports (0 = no limit) |
| `MOOD_DETECTION_ENABLED` | `true` | Detect a mood for every clip during analysis |
| `MOOD_MODEL` | *(empty)* | Optional dedicated mood model (e.g. `qwen3:4b`); health-checked, falls back to `OLLAMA_MODEL` |
| `DISK_SAFETY_MARGIN_MB` | `512` | Free space kept on the storage drive before a render starts |
| `AUTO_PROCESS_POLL_SEC` | `2.0` | Auto process scheduler tick; active runs advance one stage per tick |
| `STORAGE_ROOT` | `./storage` | Relative to `backend/` |
| `CORS_ORIGINS` | `localhost:5173,...` | Comma separated |

### Video quality

- **URL imports** ask yt-dlp for the best video + audio stream (`bv*+ba/b`) instead of MP4-only formats, sorted by resolution and frame rate. SDR is preferred (the renderer does not tone-map HDR). `DOWNLOAD_MAX_HEIGHT=2160` bounds the download; `MAX_UPLOAD_MB` still applies.
- **Renders** default to `libx264 -preset medium -crf 18` with 256 kbps AAC and mild sharpening when the 9:16 crop is upscaled. Full-range sources are normalized to limited-range `yuv420p`.
- **Previews** are cached at up to 1080 px wide / CRF 22 (previously 480 px / CRF 30). The cache is invalidated automatically when these settings change, when the clip bounds change, or when the source file is replaced.
- **Playback** uses byte ranges with stable ETag/Last-Modified validators, so seeking reuses cached bytes instead of re-downloading a clip. Media URLs carry a version from the render time, and background API polling pauses while a `<video>` is playing to keep the main thread free for decoding.
- A 720p landscape source only contains 405×720 pixels inside a 9:16 crop, so it must be upscaled. For visibly sharper clips, import 1440p/2160p sources or upload a higher-resolution file.
- Clips rendered before this change keep their old encode. Open the clip and use **Regenerate** (or **Render** in the Editor) to re-encode with the current settings.

To use an OpenAI-compatible endpoint instead of Ollama:

```env
LLM_PROVIDER=openai
OPENAI_BASE_URL=http://127.0.0.1:1234/v1
OPENAI_API_KEY=local
OPENAI_MODEL=your-model
```

(The automatic fallback path is Ollama-specific; with `openai` the primary provider is used as-is.)

---

## Storage layout

```
backend/storage/
  uploads/        original sources
  audio/          extracted 16 kHz WAV
  transcripts/    transcript JSON
  clips/          rendered MP4s + captions.ass
  thumbnails/     poster JPGs
  publish-thumbnails/  custom YouTube thumbnails
  exports/        preview cache + ZIP bundles
  music/          uploaded background tracks
  logs/jobs/      per-job JSONL logs
  models/         downloaded MediaPipe/Whisper assets
  clipforge.db    SQLite (WAL)
```

Deleting a project removes its rows and generated files. Sources are never modified in place.

---

## Tests

```powershell
cd backend
python -m pytest -q
```

Covers:

- `test_clip_ranker.py` — weights, clamping, blend, score breakdown
- `test_timestamps.py` — timestamp normalization/alignment edge cases
- `test_subtitles.py` — ASS word-highlight event generation
- `test_caption_moods.py` — mood presets, reveal modes, aspect scaling, caption toggle, style precedence
- `test_mood.py` — mood schema validation, palette/animation coercion, heuristic fallback, cache freshness, provider fallback
- `test_render_quality.py` — download/render quality defaults, aspect canvases, disk-space guard
- `test_api.py` — API validation, error envelopes, upload guards
- `test_publishing.py` — token encryption, OAuth state, resumable YouTube/Instagram flows, idempotency, retry, restart recovery, metadata mapping, Reels/Shorts compatibility (all provider HTTP mocked)
- `test_publishing_api.py` — accounts, publish defaults, thumbnail upload, public-confirmation and account guards, job filter validation
- `test_auto_edit_publish.py` — settings API, preset mapping, automatic enqueue dedupe, public-upload gates, derived statuses, lower-middle captions, dead-air trimming and shortened-output verification
- `test_pipeline_integration.py` — real FFmpeg analyze → rank → render → `ffprobe` verification with a stub LLM
- `test_llm_fallback.py` — timeout/OOM fallback selection and error propagation

The integration test is skipped automatically if FFmpeg/FFprobe are missing.

### Live end-to-end run

With FFmpeg and Ollama available:

```powershell
cd backend
python scripts/e2e_smoke.py --video ..\assets\demo_speech.mp4 --timeout 2400
```

It drives the real API through upload → Whisper → Ollama detection → approval → render → download/preview/thumbnail/ZIP, writes `assets/e2e_report.json`, and fails loudly at the first broken stage.

**Last verified run (Windows, CPU inference):** 90 s source → 189-word transcript → `qwen2.5:3b` suggested 1 ranked clip (95.4) → rendered 34 s at 1080×1920 H.264/AAC in 22 s → MP4, preview, thumbnail and ZIP all downloaded and `ffprobe`-verified. Artifacts are in `assets/` (`e2e_output.mp4`, `e2e_preview.mp4`, `e2e_thumbnail.jpg`, `e2e_bundle.zip`, `e2e_report.json`).

**Mood render verification:** the demo clip (`clip_cc17a34bf566479f92a195c2`) was detected as `inspirational` (confidence 0.94, `qwen2.5:3b`) and rendered twice. 9:16 produced 1080×1920 H.264/AAC at 30 fps with the `inspirational` preset (Verdana 60, 4 px outline, 300 px margin, `slide` 200 ms entrance, 140 ms exit). 16:9 + sentence reveal produced 1920×1080 with rescaled typography and progressive word highlighting. Both were `ffprobe`-verified.

### Live publishing check

The automated publishing tests mock every provider HTTP call, so they never create a real post. To verify a real connection:

1. Start the backend and frontend, set the OAuth credentials, and connect YouTube/Instagram in **Settings**.
2. Render a 9:16 clip and open it in the Editor (or Exports).
3. Press **Publish**, select a platform, review the metadata, choose **Private** for the first YouTube test, and confirm.
4. Watch **Publishing** until the job reaches **Published**; open the platform URL and confirm the post exists.
5. For Instagram, verify `PUBLIC_BASE_URL` is an HTTPS tunnel reachable from the public internet. The job fails with `PUBLIC_BASE_URL_REQUIRED` rather than uploading a local path if it is not.
6. Test partial failure by publishing to both platforms with one account disconnected: the connected platform should still publish, and Retry should only re-run the failed one.

### Frontend checks

```powershell
cd frontend
npm run lint    # tsc --noEmit
npm run build   # production bundle
```

---

## Troubleshooting

**`ollama pull` is slow / detection times out**
Use `qwen2.5:3b` (default) or `qwen3:0.6b`. Raise `LLM_TIMEOUT_SEC` only if you accept longer waits; lower `LLM_MAX_TOKENS` or `LLM_CHUNK_CHARS` to shrink each request.

**Ollama reports CPU-only despite an NVIDIA GPU**
Check `ollama ps` and `%LOCALAPPDATA%\Ollama\server.log`. If discovery ends with `inference compute id=cpu`, Ollama isn't seeing CUDA in that install; CPU inference still works, just slower. Reinstall the current Ollama build or set `OLLAMA_NUM_GPU=0` to make the CPU path explicit.

**Whisper logs `cublas64_12.dll is not found`**
The CUDA runtime isn't complete for `ctranslate2`. With `WHISPER_DEVICE=auto` the transcriber retries once on CPU `int8` and records the device it actually used. Set `WHISPER_DEVICE=cpu` to skip the attempt.

**`Library cublas64_12.dll is not found` with `WHISPER_DEVICE=cuda`**
Explicit `cuda` surfaces the error instead of falling back. Use `auto` or `cpu`.

**PyAV / `metadata_errors` import error**
Keep `av==18.1.0` pinned. PyAV 19 removed an argument that `faster-whisper 1.2.1` still passes.

**Face detection downloads a model on first render**
MediaPipe lazily fetches `blaze_face_short_range.tflite` into `storage/models`. If the download fails, the renderer falls back to Haar cascades and then a center crop, and the clip is still produced.

**Render fails on a multi-speaker clip**
Auto mode tries a split-screen layout when two faces are tracked. If that layout fails, the worker retries a single tracked crop automatically.

**Render fails with "Not enough disk space"**
The worker keeps `DISK_SAFETY_MARGIN_MB` (default 512 MB) free and needs roughly the clip size for temp files. The error names the total requirement. Free space, lower the margin, or point `STORAGE_ROOT` at a larger drive.

**Mood looks wrong for a clip**
Open the clip in the Editor → Mood → **Re-detect**, or switch to **Manual** and pick the mood you want. Mood detection is advisory: manual override and caption presets always win, and `MOOD_DETECTION_ENABLED=false` skips detection entirely.

**Nothing renders / FFmpeg not found**
Run `ffmpeg -version` in the same terminal that starts the backend, or set absolute `FFMPEG_BINARY` / `FFPROBE_BINARY` paths.

---

## Honest limitations

- Clip quality depends on the local model. 3B models are usable but less consistent than 7B+; the schema validator and repair pass catch malformed JSON, not weak editorial judgment.
- On this machine `qwen2.5:7b` exceeded the 5-minute chunk timeout on CPU, so the 3B default is a deliberate speed/reliability trade-off. Detection of a single 90 s chunk with 3B still took ~3 minutes.
- Scoring is an editorial heuristic, not a learned virality predictor. Weights are fixed and visible on purpose.
- Transcription accuracy tracks the Whisper model size; `small` is a compromise for 16 GB RAM.
- Face-aware reframing tracks detected faces; it does not do full speaker diarization or semantic subject tracking.
- URL ingest is for content you own or are authorized to process. The SSRF guard blocks private/loopback targets.
- Renders are single-worker by default to avoid RAM spikes; batch rendering is sequential.
- Research on the reference products and the exact findings (including failed fetches) are recorded in [`docs/PRODUCT_RESEARCH.md`](docs/PRODUCT_RESEARCH.md). Architecture and data flow live in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Project layout

```
backend/
  app/
    api/            FastAPI routers (projects, jobs, clips, exports, system, files)
    core/           config-adjacent helpers, errors, logging, progress
    db/             SQLAlchemy models + session
    services/       probe, transcriber, detector, ranker, renderer, subtitles,
                    reframe, scenes, export manager, LLM providers
    workers/        job state machines, queue, runtime
  scripts/          e2e_smoke.py, asset generation
  tests/
frontend/
  src/
    components/     UI primitives, cards, overlays
    lib/            typed API client, query hooks, formatting, status maps
    pages/          the six screens
docs/
  PRODUCT_RESEARCH.md
  ARCHITECTURE.md
assets/             demo media + E2E artifacts
```
