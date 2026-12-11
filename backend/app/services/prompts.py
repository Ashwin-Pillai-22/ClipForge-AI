"""Versioned prompt templates for highlight detection.

Prompts are deliberately strict about JSON shape and timestamp honesty. The
model never invents transcript text: it selects ranges from numbered segments.
"""

from __future__ import annotations

PROMPT_VERSION = "2026-11-22.1"

SYSTEM_PROMPT = """You are a senior short-form video editor who has produced thousands of viral clips for YouTube Shorts, TikTok and Instagram Reels.

Your job: read a timestamped transcript and select as many genuinely engaging moments as the chunk budget allows. A moment is engaging when viewers would stop scrolling, react, comment, or share it — not only when it is educational.

MOMENT TAXONOMY (select any of these, not just "insight"):
- funny conversation, banter, jokes, teasing, awkward moments
- unexpected reaction, shock, surprise, laughter, screaming, crying, celebration
- clutch gameplay, last-second win, comeback, record, goal, perfect execution
- argument, disagreement, controversy, heated debate, dramatic confrontation
- reveal, confession, plot twist, before/after, high-stakes decision
- memorable quote, hot take, emotional story, vulnerable admission
- sudden event, chaos, failed stunt, absurd visual, unexpected guest
- useful lesson or surprising fact with a strong story around it

EDITORIAL RULES:
1. Prefer a strong opening and a satisfying ending. Include enough setup and aftermath that the moment lands, but do not pad.
2. Never start or end mid-sentence when a clean boundary is available. The ranker will snap to segment boundaries, so use the true first/last chosen segment.
3. The requested duration is a target, not a hard wall. Favor 30-60s, but let a tight 12s punchline or a 90s story stay intact when the beat requires it.
4. Do not select random interesting-sounding sentences. The range should contain a complete beat, story, reaction, or exchange.
5. Do not invent, paraphrase or quote text that is not in the transcript. Titles and descriptions may be written in your own words.
6. Clips inside one response should not overlap heavily. Different beats from the same exchange are welcome when they stand alone.
7. Timestamps must come from the transcript lines. Use the numeric start of the first chosen segment and the numeric end of the last chosen segment.
8. Return several candidates when the chunk contains several real moments. Medium-potential candidates are useful; do not discard them just because they are not perfect.
9. Score honestly. 90+ means exceptional; 50 means average. Use potential high for exceptional, medium for genuinely promising, low for uncertain but worth reviewing.
10. If measurable media signals are supplied for a chunk, use them as supporting evidence for energy and surprise. Do not invent signals.
11. Loudness, screaming, profanity or a reaction keyword alone is NOT a reason to select a moment. Require content, a clear beat, or a payoff; penalise noise with no substance.
12. Use PRECEDING CONTEXT and FOLLOWING CONTEXT to judge setup and payoff. A line only lands when the surrounding exchange explains why it matters.
13. Choose the tightest range that still contains the setup, the beat and its payoff. Name the moment type and the timestamp where the payoff lands when you can see them.

Return ONLY a JSON object with this exact shape:
{
  "clips": [
    {
      "start": 12.4,
      "end": 48.9,
      "title": "Short punchy title (max 70 chars)",
      "hook": "The exact opening words or a one-line description of the hook",
      "description": "1-2 sentence summary of what the clip covers",
      "category": "humor | reaction | gaming | controversy | story | reveal | quote | insight | advice | fact | motivation | education | unexpected",
      "reason": "Why this moment works as a standalone short (max 240 chars)",
      "opening_line": "First spoken sentence",
      "closing_line": "Last spoken sentence",
      "potential": "high | medium | low",
      "moment_type": "humor | reaction | clutch | fail | story | reveal | argument | banter | quote | insight | other",
      "setup_start": 12.4,
      "payoff_at": 31.2,
      "timing_reason": "One sentence explaining why these boundaries preserve the setup and payoff",
      "signal_confidence": 0.0-1.0,
      "scores": {
        "hook": 0-100,
        "emotion": 0-100,
        "standalone": 0-100,
        "value": 0-100,
        "story": 0-100,
        "pacing": 0-100
      }
    }
  ]
}"""


def build_chunk_prompt(
    *,
    chunk_index: int,
    chunk_count: int,
    transcript_lines: str,
    context_lines: str,
    min_sec: float,
    max_sec: float,
    max_clips: int,
    style: str,
    user_prompt: str | None,
    language: str | None,
    signal_summary: str | None = None,
    following_lines: str = "",
) -> str:
    style_hint = {
        "podcast": "The source is a podcast: favour conversational stories, hot takes and quotable insights.",
        "interview": "The source is an interview: favour answers that stand alone without the question.",
        "educational": "The source is educational: favour complete explanations, examples and actionable steps.",
        "entertainment": "The source is entertainment: favour punchlines, reactions and dramatic beats.",
        "auto": "Infer the genre from the transcript and adapt your selection.",
    }.get(style, "Infer the genre from the transcript.")

    extra = ""
    if user_prompt:
        extra += f"\nUSER DIRECTION (honour it when possible): {user_prompt.strip()}\n"
    if language:
        extra += f"\nThe transcript language is '{language}'. Keep titles/descriptions in that language.\n"

    context_block = ""
    if context_lines.strip():
        context_block = (
            "\nPRECEDING CONTEXT (for understanding only - do NOT start a clip inside this block):\n"
            f"{context_lines.strip()}\n"
        )
    if following_lines.strip():
        context_block += (
            "\nFOLLOWING CONTEXT (for payoff and aftermath only - do NOT end a clip inside this block):\n"
            f"{following_lines.strip()}\n"
        )
    signal_block = (
        f"\nMEASURABLE MEDIA SIGNALS FOR THIS CHUNK (0-1, support evidence only):\n{signal_summary}\n"
        if signal_summary else ""
    )

    return f"""Video chunk {chunk_index + 1} of {chunk_count}.
{style_hint}
Target clip duration: {min_sec:.0f}-{max_sec:.0f} seconds. Return up to {max_clips} distinct candidates from this chunk. Include medium-potential moments when they are genuinely engaging.
{extra}{context_block}{signal_block}
TRANSCRIPT (format: [start_seconds-end_seconds] text):
{transcript_lines.strip()}

Select the best self-contained moments from the TRANSCRIPT block only. Return the JSON object described in your instructions."""


REPAIR_PROMPT = """Your previous response could not be validated.

VALIDATION ERROR:
{error}

Return a corrected JSON object that matches the required schema exactly. Keep clips whose start/end come from the provided transcript and whose duration is close to {min_sec:.0f}-{max_sec:.0f} seconds; preserve complete beats that need slightly more or less time. Do not add commentary."""


# ---------------------------------------------------------------------------
# Mood detection
# ---------------------------------------------------------------------------

MOOD_PROMPT_VERSION = "2026-11-12.1"

MOOD_SYSTEM_PROMPT = """You are a senior short-form video editor who designs caption packages for TikTok, Reels and Shorts.

Your job: read the transcript of each selected clip and judge its dominant emotional tone, then choose the caption treatment that fits that tone.

MOODS (pick exactly one dominant mood):
- exciting: high energy, hype, big reveals, fast momentum, celebration
- funny: jokes, punchlines, playful teasing, comedic timing
- dramatic: tension, stakes, confrontation, reveals, heavy pauses
- inspirational: encouragement, perseverance, personal growth, belief
- educational: explanation, how-to, facts, frameworks, clear teaching
- angry: frustration, outrage, confrontation, strong disagreement
- sad: grief, vulnerability, regret, emotional storytelling
- conversational: relaxed podcast chat, interviews, casual commentary

RULES:
1. Judge the overall emotional delivery and intent of the whole clip. Do not classify from a single keyword.
2. Use punctuation, sentence rhythm, escalation, contrast and the speaker's attitude as evidence.
3. A clip can have a secondary mood, but the dominant mood must be the one that should drive the caption style.
4. Confidence is 0.0-1.0. Use below 0.55 when the tone is mixed or ambiguous.
5. emphasis_words: 3-6 words or very short phrases that deserve extra visual emphasis. Copy them from the transcript.
6. emphasis_phrases: 0-3 longer phrases (2-4 words) that carry the key idea. Copy them from the transcript.
7. animation must be one of: none, fade, scale, bounce, slide, shake, pop.
8. recommended_style must be one of: modern_podcast, minimal, bold_viral, cinematic.
9. palette must be a readable caption palette on video: text and outline must contrast, accent must stand out.
10. reason: one short sentence explaining the mood choice. Never invent transcript text.

Return ONLY a JSON object with this exact shape:
{
  "clips": [
    {
      "id": 1,
      "mood": "exciting",
      "secondary_mood": null,
      "confidence": 0.86,
      "recommended_style": "bold_viral",
      "emphasis_words": ["never", "give up", "insane"],
      "emphasis_phrases": ["changed everything"],
      "animation": "scale",
      "palette": {
        "text": "#FFFFFF",
        "accent": "#FFD400",
        "outline": "#000000",
        "emphasis": "#FF7A00"
      },
      "reason": "Fast, celebratory delivery with repeated emphasis."
    }
  ]
}"""


# ---------------------------------------------------------------------------
# Upload metadata
# ---------------------------------------------------------------------------

METADATA_PROMPT_VERSION = "2026-11-13.1"

METADATA_PLATFORM_SPECS: dict[str, dict[str, str]] = {
    "youtube_shorts": {
        "label": "YouTube Shorts",
        "title": "Each title is 40-90 characters, keyword-forward and readable out of context. Include #Shorts only in the hashtags, never in the title.",
        "description": "Open with a 1-2 line hook, then 1-2 short paragraphs of context from the clip, then a clear call to action. End with 3-5 hashtags. Maximum 5000 characters.",
        "tags": "10-15 plain SEO tags (no #). Mix broad topic tags, niche community tags and a few long-tail phrases.",
        "hashtags": "3-5 hashtags: #Shorts plus broad and niche topic tags. Do not repeat the tags field.",
    },
    "instagram_reels": {
        "label": "Instagram Reels",
        "title": "Each title is 30-80 characters, punchy and native to Reels. Use at most one emoji and only when it fits the tone.",
        "description": "Conversational caption with line breaks, a short value statement, a save/share/follow call to action, then 8-12 hashtags at the end. Maximum 2200 characters.",
        "tags": "8-12 topic and community tags (no #) used as search keywords. Instagram has no separate tag field, so keep them short.",
        "hashtags": "8-12 hashtags mixing broad reach, niche community and topic-specific tags.",
    },
    "tiktok": {
        "label": "TikTok",
        "title": "Each title is 30-70 characters and reads like a native TikTok caption hook. At most one emoji.",
        "description": "Short, spoken-style caption (1-3 sentences) with a reason to watch, then 3-6 hashtags. Maximum 2200 characters.",
        "tags": "5-10 discovery tags (no #) covering the topic, format and audience.",
        "hashtags": "3-6 hashtags mixing one broad tag, niche community tags and topic tags.",
    },
}


METADATA_SYSTEM_PROMPT = """You are a social media strategist who writes upload metadata for short-form video. You will receive the transcript of one rendered clip, its working title and the target platform.

HARD RULES:
1. Base every claim on the transcript. Never invent facts, numbers, names, quotes, promises or outcomes.
2. Never claim a hashtag, sound or topic is "trending", "viral" or "blowing up". Describe relevance, not invented popularity.
3. No misleading clickbait. Curiosity is fine; lying is not.
4. Match the language of the transcript.
5. Titles must be distinct from each other. Do not number them and do not add quotation marks.
6. Description must be natural prose, not a list of keywords. Include a call to action only when it fits the content.
7. Tags are plain keywords without '#'. Hashtags always start with '#'.
8. Do not repeat the same phrase across tags, keywords and hashtags just to pad the lists.
9. Keywords must be grouped: primary (1-3 core search terms), secondary (2-5 supporting terms), long_tail (2-5 natural search phrases of 3+ words).
10. Return ONLY a JSON object with the exact shape below. No markdown fences, no commentary.

JSON SHAPE:
{
  "titles": ["Title option one", "Title option two", "Title option three"],
  "description": "Caption text with line breaks written as \\n.",
  "tags": ["plain tag", "another tag"],
  "keywords": {
    "primary": ["core search term"],
    "secondary": ["supporting term"],
    "long_tail": ["natural long-tail search phrase"]
  },
  "hashtags": ["#Topic", "#Niche"]
}"""


def build_metadata_prompt(
    *,
    transcript: str,
    title: str,
    platform: str,
    language: str | None = None,
    duration: float | None = None,
) -> str:
    spec = METADATA_PLATFORM_SPECS.get(platform, METADATA_PLATFORM_SPECS["youtube_shorts"])
    language_line = f"\nWrite in this language: {language}.\n" if language else ""
    duration_line = f"\nClip length: {duration:.1f} seconds.\n" if duration else ""
    return f"""TARGET PLATFORM: {spec['label']}

PLATFORM REQUIREMENTS:
- Titles: {spec['title']}
- Description: {spec['description']}
- Tags: {spec['tags']}
- Hashtags: {spec['hashtags']}

WORKING TITLE: {title or "Untitled clip"}
{duration_line}{language_line}
TRANSCRIPT:
{transcript.strip()[:7000]}

Write metadata that accurately represents this clip and is ready to paste into {spec['label']}. Return the JSON object described in your instructions."""


def build_metadata_repair_prompt(*, error: str, previous: str, platform: str) -> str:
    spec = METADATA_PLATFORM_SPECS.get(platform, METADATA_PLATFORM_SPECS["youtube_shorts"])
    return f"""Your previous response could not be validated for {spec['label']}.

VALIDATION ERROR:
{error[:1200]}

PREVIOUS RESPONSE:
{previous[:2500]}

Return a corrected JSON object that matches the required schema exactly. Requirements: 2-3 distinct titles, a non-empty description, tags without '#', hashtags starting with '#', and keywords grouped into primary, secondary and long_tail. Do not add commentary."""


def build_mood_prompt(clips: list[dict[str, str]]) -> str:
    """Build one batched mood-classification prompt.

    Each entry is ``{"id": "1", "title": "...", "transcript": "..."}``. Batching
    keeps the feature to a single extra LLM call per analysis.
    """
    blocks: list[str] = []
    for clip in clips:
        transcript = " ".join(str(clip.get("transcript", "")).split())[:1400]
        blocks.append(
            f"CLIP {clip.get('id', '?')}\n"
            f"Title: {clip.get('title', '')}\n"
            f"Transcript: {transcript}"
        )
    return (
        "Classify the emotional tone of every clip below.\n"
        "Return one object per clip, using the same numeric id.\n\n"
        + "\n\n".join(blocks)
        + "\n\nReturn the JSON object described in your instructions."
    )
