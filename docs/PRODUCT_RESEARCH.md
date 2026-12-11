# ClipForge AI — Product Research

**Research date:** 2026-11-12
**Purpose:** Understand the workflows, information architecture, and editing affordances of leading AI clipping products so ClipForge AI can deliver equivalent *open-source* value without copying proprietary code, branding, or assets.

---

## 1. Research method and access log

| Target | Access | Outcome |
| --- | --- | --- |
| https://www.opus.pro/ | Direct HTTP fetch (markdown) | **Success.** Marketing site, FAQ (structured data), workflow claims, supported inputs/languages. |
| https://vizard.ai/ | Direct HTTP fetch (markdown) | **Success.** Marketing site, templates, supported use-cases, workflow claims. |
| https://www.captions.ai/ | Direct HTTP fetch (markdown) | **Success.** Caption/AI-edit feature surface, style names, positioning. |
| OpusClip help-center article on virality score | Direct fetch | **Failed (HTTP 404).** Exact scoring formula is not public; recorded as unavailable. |
| Vizard help-center article | Direct fetch | **Failed (HTTP 404).** Recorded as unavailable. |
| General web search (OpusClip/Vizard internals) | Search integration | **Failed (HTTP 402 from provider).** Recorded; no claims below depend on search results. |
| Product dashboards (clip.opus.pro, app.vizard.ai) | Not accessed | Require authenticated accounts; deliberately not scraped. |
| FFmpeg / faster-whisper / MediaPipe / PySceneDetect / FastAPI docs | Official documentation + local package introspection | Used for implementation decisions; see `ARCHITECTURE.md`. |

> **Honesty note:** Anything not directly observed is labelled as *inferred* or *industry-standard*. No proprietary assets, copy, or source code were used.

---

## 2. OpusClip — observed product model

### 2.1 Input workflow (observed on marketing site + FAQ)

- Primary CTA is a single "drop a video link or upload a file" box.
- Supported file sources: local upload plus links from YouTube, Google Drive, Vimeo, Zoom, Rumble, Twitch, Facebook, LinkedIn, Twitter, Loom, Riverside, StreamYard.
- Supported languages: 25+ (English, German, Spanish, French, Portuguese, Italian, Dutch, Russian, Polish, Indonesian, Ukrainian, Swedish, Turkish, Norwegian, Croatian, Romanian, Slovak, Greek, Danish, Finnish, Hungarian, Czech, Japanese, Korean, Vietnamese).
- Positioning of the newest model ("ClipAnything"): works on podcasts, interviews, vlogs, gaming, sports, explainer videos, and content with little dialogue — i.e. multimodal understanding, not transcript-only.
- Explicit claim of **natural-language prompting** to clip a specific moment ("find the part where…").

**Product implication for ClipForge:** the upload step must accept any FFmpeg-decodable file, expose a URL ingestion path, and treat "no speech / low speech" as a first-class case rather than a hard failure. A natural-language prompt field is a cheap, high-value addition.

### 2.2 Analysis and clip selection

Observed claims:
- Analyzes content "in relation to the latest social and marketing trends" and builds "a comprehensive understanding" of the video before selecting highlights.
- Rearranges highlights into a coherent short, then polishes with dynamic captions, AI relayout, transitions, and a closing call-to-action.
- Virality scoring is advertised but the formula is **not public** (help article 404). We therefore treat scoring as *editorial estimation*, never as a view prediction.

**Product implication:** we should not imitate a proprietary score. Instead expose a transparent, weighted, explainable score (hook, emotion, standalone context, value, story completeness, pacing) with per-dimension breakdown and an explicit disclaimer.

### 2.3 Reframing

- "ReframeAnything": resizes any video for any platform, keeps moving subjects centered with AI object tracking; manual tracking lets the user instruct the AI what to follow.
- This confirms the industry baseline: **tracking-based crop**, not center-crop, plus a manual override.

**Product implication:** implement face/subject tracking with keyframed crop, a center-crop fallback, and a manual focal-point control. Never silently center-crop a landscape podcast.

### 2.4 Captions and editing

- Automatic captions advertised at ~99% accuracy, freely editable.
- Brand templates: font style, colors, logo, intro/outro.
- Team workspace, API, publishing integrations.

**Product implication:** caption presets + full style controls (font, size, position, highlight color, stroke) + editable transcript text. Publish integrations are out of scope for a local MVP; download/ZIP is the export contract.

### 2.5 UX pattern summary

1. Single intake box → project created immediately.
2. Processing screen with staged status (upload → transcribe → analyze → render).
3. "Clip review" grid of scored candidates with thumbnail, title, score, duration, transcript excerpt.
4. Per-clip editor (captions, reframe, trim) and bulk actions.
5. Export library with per-clip download and bulk download.

---

## 3. Vizard.ai — observed product model

### 3.1 Positioning and workflow

- "Turn your long video into viral clips with AI magic"; "Try it free. No sign up needed" and an upload CTA on the hero.
- Target channels named explicitly: TikTok, Instagram, YouTube Shorts.
- Workflow: upload long video → AI finds highlights → clip generation → editing interface → export.
- Template gallery (22 templates in their agent product) spanning talking head, podcast clips, tutorial, explainer, UGC ad, webinar, etc.
- Knowledge base, roadmap, and help center exist; specific help articles were not retrievable (404), so detailed internal behaviour is marked *inferred*.

### 3.2 Transcript-based editing (industry-standard, inferred from feature set)

- Transcript is the editing surface: selecting text selects video time; deleting text deletes video.
- Highlight detection is transcript-first with visual signals layered on.
- Editing interface exposes: clip list, preview player, caption editor, aspect-ratio/reframe controls, brand kit.

**Product implication:** the review studio should put the transcript next to the player and allow timestamp editing by text selection or numeric input. A full text-based editor (delete words → cut video) is a stretch goal; timestamp scrubbing + transcript preview is the MVP.

### 3.3 Multi-format output

- 9:16, 1:1, 16:9 outputs; caption burn-in; brand presets.
- Bulk operations and team collaboration are part of the paid surface.

**Product implication:** architecture must allow multiple aspect ratios and presets even if the MVP ships 9:16 first.

---

## 4. Captions.ai — observed product model

### 4.1 Caption system

- "Automatic captions with stylized fonts", 100+ caption styles, 100+ languages.
- Style names observed (Prism Pro, Paper II, Prime, Elevate, Impact II, Sketch, Lens, Vista, Pop, Orbit, Y2K, Form, Bloom, Chalk, Linen, Evo, Focus, Lift, Stack, Align) indicate the market expects **named, opinionated presets**, not raw font pickers.
- Features adjacent to clipping: translation/subtitles, denoise, trim pauses/filler words, eye-contact correction, AI B-roll, music generation.

### 4.2 Animation cues

- Word-level emphasis, pop/scale-in, color highlighting, mixed case (uppercase) treatments, outlined text, and safe-zone-aware placement.
- Styles are applied globally and previewed instantly on the timeline.

**Product implication:** ship four strong presets (Modern Podcast, Minimal, Bold Viral, Cinematic) with per-preset ASS generation, plus advanced overrides. Instant preview matters more than a hundred knobs.

### 4.3 Editing UX

- Chat/prompt-based editing ("add B-roll", "make it punchier") alongside a timeline.
- Timeline + prompt + preview is the emerging standard.

**Product implication:** keep the MVP deterministic and inspectable (explicit controls, real render jobs) rather than a chat that pretends to edit.

---

## 5. Cross-product synthesis

### 5.1 Table-stakes features (must ship)

| Capability | OpusClip | Vizard | Captions | ClipForge MVP |
| --- | --- | --- | --- | --- |
| Upload / URL ingest | ✅ | ✅ | ✅ | ✅ upload + authorized URL |
| Timestamped transcript | ✅ | ✅ | ✅ | ✅ word + segment level |
| AI highlight detection | ✅ | ✅ | ✅ | ✅ LLM over transcript chunks |
| Explainable clip score | partial | partial | n/a | ✅ 6-dimension weighted score |
| Review / approve / reject | ✅ | ✅ | ✅ | ✅ |
| Vertical reframe | ✅ tracked | ✅ | ✅ | ✅ face-tracked keyframed crop + fallback |
| Animated captions | ✅ | ✅ | ✅ | ✅ ASS word highlighting, 4 presets |
| Per-clip editor | ✅ | ✅ | ✅ | ✅ timestamps, title, caption style |
| Download / bulk ZIP | ✅ | ✅ | ✅ | ✅ |
| Regenerate with new settings | ✅ | ✅ | ✅ | ✅ |
| Publish to socials | ✅ | ✅ | ✅ | ❌ out of scope (documented) |
| B-roll / avatars / eye contact | ✅/partial | partial | ✅ | ❌ out of scope (documented) |

### 5.2 Differentiators we can realistically own

1. **Fully local, inspectable pipeline.** No upload to a third party. Every stage writes artifacts (metadata JSON, transcript JSON, candidate JSON, ASS, render log) the user can open.
2. **Transparent scoring.** Per-dimension breakdown + rationale, explicitly labelled editorial estimate.
3. **Provider-agnostic AI.** Ollama by default; any OpenAI-compatible endpoint optional.
4. **Deterministic rendering.** Reproducible FFmpeg command recorded per clip.
5. **Agent-shaped extension points.** Typed pipeline stages + tool-style services make it straightforward to add scene-aware selection, B-roll, or a chat operator later.

### 5.3 What requires paid/external services (and is therefore excluded)

- Trend-aware virality prediction (requires platform trend data).
- Cloud GPU transcription at scale (we use local faster-whisper with CPU fallback).
- Social publishing OAuth integrations.
- Generative B-roll / avatars / voice cloning.
- Automatic dubbing/translation at production quality (we expose language detection only).

---

## 6. Feature plan derived from research

### P0 — MVP (implemented in this build)

1. Project intake: drag-drop upload, URL ingest (yt-dlp), metadata validation, progress.
2. Media probe + audio extraction (FFmpeg/ffprobe).
3. faster-whisper transcription with word timestamps, language detection, graceful failure, persistent JSON.
4. LLM highlight detection over overlapping transcript chunks, strict Pydantic validation, retry + repair pass.
5. Transparent scoring, dedupe, overlap resolution, duration/sentence-boundary validation.
6. Review studio: score cards, transcript, source preview, approve/reject/edit timestamps/titles, bulk approve.
7. Renderer: 1080×1920 H.264/AAC, face-aware reframe, ASS animated captions, loudness normalization, optional music, optional zoom, thumbnail, verification.
8. Export library: in-app preview, individual download, ZIP bulk download, regenerate.
9. Job system: persisted states, logs, progress from real work, retry, cancel.
10. Tests for scoring/timestamps + pipeline integration.

### P1 — next (designed for, not built)

- 1:1 and 16:9 outputs; multi-speaker split-screen refinement.
- Text-based editing (delete words → ripple cut).
- Scene-aware visual scoring via PySceneDetect signals fused with transcript scores.
- B-roll insertion, auto reframing for non-face subjects.
- WebSocket progress (SSE/polling already sufficient).
- Redis/Celery worker backend (interface already abstracted).

### P2 — later

- Trend-aware ranking, publishing integrations, team workspaces, brand kits, translation/dubbing.

---

## 7. Design direction derived from research

- **Dark, editorial, production-tool feel** — charcoal (#0B0B0F), raised panels (#141419), violet primary (#7C5CFF) with a hot-red secondary (#FF3B5C) for energy/score heat.
- **Three-column studio**: clip rail → player + timeline → inspector (score, transcript, edit).
- **Numbers that mean something**: duration, word count, score with breakdown, render time, file size.
- **No fake progress**: every percentage is derived from completed segments/chunks/frames.
- **Empty states that teach**: explain what to upload and what will happen.
- **Micro-interactions**: Framer Motion for panel transitions, score ring fill, clip card selection. Sparingly.

---

## 8. Sources

- OpusClip homepage and FAQ structured data — https://www.opus.pro/ (fetched 2026-11-12)
- Vizard homepage — https://vizard.ai/ (fetched 2026-11-12)
- Captions homepage — https://www.captions.ai/ (fetched 2026-11-12)
- FFmpeg filters documentation (ass, crop, loudnorm, sidechaincompress) — https://ffmpeg.org/ffmpeg-filters.html
- faster-whisper repository/docs — https://github.com/SYSTRAN/faster-whisper
- MediaPipe Tasks (Face Detector) — https://ai.google.dev/edge/mediapipe/solutions/vision/face_detector
- PySceneDetect documentation — https://www.scenedetect.com/docs/
- FastAPI documentation — https://fastapi.tiangolo.com/
- SQLAlchemy 2.0 ORM documentation — https://docs.sqlalchemy.org/en/20/
- ASS/SSA subtitle format reference (Aegisub) — https://aegisub.org/docs/latest/ass_tags/
