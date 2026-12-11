import { memo, useMemo, type CSSProperties } from "react";
import type { CaptionAnimation, RenderSettings, TranscriptWord } from "../lib/types";
import { captionScale, resolveCaptionStyle } from "../lib/captionStyle";
import { cn } from "../lib/format";

interface CaptionChunk {
  start: number;
  end: number;
  words: TranscriptWord[];
}

const ANIMATION_CLASS: Record<string, string> = {
  pop: "cf-pop",
  scale: "cf-scale",
  bounce: "cf-bounce",
  slide: "cf-slide",
  shake: "cf-shake",
  fade: "cf-fade",
  none: "",
};

function chunkWords(words: TranscriptWord[], maxWords = 4): CaptionChunk[] {
  const chunks: CaptionChunk[] = [];
  let current: TranscriptWord[] = [];
  const flush = () => {
    if (!current.length) return;
    chunks.push({ start: current[0].start, end: current[current.length - 1].end, words: current });
    current = [];
  };
  for (const word of words) {
    const previous = current[current.length - 1];
    if (previous && (word.start - previous.end > 0.55 || current.length >= maxWords)) {
      flush();
    }
    current.push(word);
  }
  flush();
  return chunks;
}

function tokenKey(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9']+/g, "");
}

export const CaptionOverlay = memo(function CaptionOverlay({
  words,
  currentTime,
  settings,
  mood,
  fallbackText,
  className,
}: {
  words: TranscriptWord[];
  currentTime: number;
  settings: Partial<RenderSettings>;
  mood?: Parameters<typeof resolveCaptionStyle>[1];
  fallbackText?: string | null;
  className?: string;
}) {
  const style = resolveCaptionStyle(settings, mood);
  const aspect = settings.aspect_ratio ?? "9:16";
  const { dims, fontCqw, outlineCqw } = captionScale(style, aspect);

  const emphasisTokens = useMemo(() => {
    if (!style.emphasisOn) return new Set<string>();
    const tokens = new Set<string>();
    for (const phrase of mood?.emphasis_phrases ?? []) {
      for (const part of phrase.toLowerCase().split(/\s+/)) {
        const key = tokenKey(part);
        if (key) tokens.add(key);
      }
    }
    for (const word of mood?.emphasis_words ?? []) {
      const key = tokenKey(word);
      if (key) tokens.add(key);
    }
    return tokens;
  }, [style.emphasisOn, mood?.emphasis_phrases, mood?.emphasis_words]);

  const chunks = useMemo(() => chunkWords(words, style.maxWords), [words, style.maxWords]);

  const activeChunk =
    chunks.find((chunk) => currentTime >= chunk.start - 0.08 && currentTime <= chunk.end + 0.18) ??
    (currentTime < (chunks[0]?.start ?? 0) ? chunks[0] : undefined) ??
    chunks[chunks.length - 1];

  const activeWordIndex = activeChunk
    ? activeChunk.words.findIndex((word) => currentTime >= word.start - 0.02 && currentTime <= word.end + 0.04)
    : -1;

  const lastSpokenIndex = activeChunk
    ? activeChunk.words.reduce((latest, word, index) => (currentTime >= word.start - 0.02 ? index : latest), -1)
    : -1;

  if (!style.captionsEnabled) return null;

  // The container query context lives on the outer element only. `cqw` on the
  // same element that declares `container-type` resolves against the viewport,
  // not the element's own width, which made the preview font track the browser
  // window instead of the video frame.
  const containerStyle: CSSProperties = {
    containerType: "inline-size",
  };

  const typeStyle: CSSProperties = {
    fontSize: `${fontCqw}cqw`,
    color: style.textColor,
    fontFamily: style.font,
    letterSpacing: style.spacing,
    textShadow:
      outlineCqw > 0
        ? [
            `${outlineCqw * 0.5}cqw 0 0 ${style.outlineColor}`,
            `-${outlineCqw * 0.5}cqw 0 0 ${style.outlineColor}`,
            `0 ${outlineCqw * 0.5}cqw 0 ${style.outlineColor}`,
            `0 -${outlineCqw * 0.5}cqw 0 ${style.outlineColor}`,
            `0 ${outlineCqw * 0.65}cqw ${outlineCqw * 0.85}cqw ${style.outlineColor}`,
          ].join(", ")
        : "0 0.06em 0.4em rgba(0,0,0,0.55)",
    fontWeight: style.bold,
    lineHeight: 1.16,
  };

  // Vertical placement mirrors subtitle_generator._alignment_and_pos: margins
  // are authored against a 1920px-tall frame and scale with the output height.
  const marginPx = Math.max(90, Math.min(dims.height - 120, style.marginV * (dims.height / 1920)));
  const edgePct = (marginPx / dims.height) * 100;
  const verticalStyle: CSSProperties =
    style.position === "top"
      ? { top: `${edgePct}%` }
      : style.position === "middle"
        ? { top: "50%", transform: "translateY(-50%)" }
        : { bottom: `${edgePct}%` };

  const animationClass = ANIMATION_CLASS[style.animation] ?? "";
  const spokenIndex = style.sentenceMode ? lastSpokenIndex : activeWordIndex >= 0 ? activeWordIndex : lastSpokenIndex;

  return (
    <div className={cn("pointer-events-none absolute inset-0 z-10 overflow-hidden", className)} style={containerStyle}>
      <div className="absolute inset-x-[6%]" style={{ ...typeStyle, ...verticalStyle }}>
        {activeChunk ? (
          <div
            key={`${activeChunk.start}-${style.sentenceMode ? "sentence" : "word"}`}
            className={cn(
              "flex flex-wrap items-center justify-center gap-x-[0.28em] gap-y-[0.08em] text-center",
              style.sentenceMode && animationClass,
            )}
          >
            {activeChunk.words.map((word, index) => {
              const spoken = index <= spokenIndex;
              if (!style.sentenceMode && !spoken) return null;
              const isActive = index === activeWordIndex;
              const display = style.uppercase ? word.word.toUpperCase() : word.word;
              const isEmphasis = spoken && emphasisTokens.has(tokenKey(word.word));
              const activeColor = isEmphasis ? style.emphasisColor : style.highlightColor;
              const wordAnimation: CaptionAnimation | "" = !style.sentenceMode && isActive ? style.animation : "";
              return (
                <span
                  key={`${word.start}-${index}${isActive ? "-active" : ""}`}
                  className={cn("inline-block", ANIMATION_CLASS[wordAnimation] ?? "")}
                  style={
                    isActive && style.pill
                      ? {
                          backgroundColor: activeColor,
                          color: style.preset === "bold_viral" ? "#111111" : "#FFFFFF",
                          padding: "0.02em 0.18em",
                          borderRadius: "0.18em",
                          boxShadow: `0 0 0 0.04em ${activeColor}`,
                          textShadow: "none",
                          transform: isEmphasis ? "scale(1.12)" : undefined,
                        }
                      : isActive
                        ? { color: activeColor, textShadow: typeStyle.textShadow, transform: isEmphasis ? "scale(1.12)" : undefined }
                        : isEmphasis
                          ? { color: style.emphasisColor, textShadow: typeStyle.textShadow }
                          : undefined
                  }
                >
                  {display}
                </span>
              );
            })}
          </div>
        ) : fallbackText ? (
          <div className="text-center">{fallbackText}</div>
        ) : null}
      </div>
    </div>
  );
});
