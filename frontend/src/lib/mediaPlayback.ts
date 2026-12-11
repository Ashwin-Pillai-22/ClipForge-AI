import { useEffect, useMemo, useSyncExternalStore } from "react";

/**
 * Tiny shared store for "is any <video> playing?".
 *
 * React Query polls several endpoints every few seconds. Parsing those JSON
 * responses while a video decodes is enough to stutter playback on modest
 * machines, so the query hooks use this signal to pause polling while media is
 * active. Video elements report their own lifecycle; an unmount always clears
 * the marker even if the browser never fires `pause`.
 */

const active = new Set<string>();
const listeners = new Set<() => void>();
let version = 0;

function notify() {
  version += 1;
  for (const listener of listeners) listener();
}

export function subscribeMediaPlayback(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getMediaPlaybackSnapshot() {
  return version;
}

export function setMediaPlaying(id: string, playing: boolean) {
  const wasActive = active.has(id);
  if (playing === wasActive) return;
  if (playing) active.add(id);
  else active.delete(id);
  notify();
}

export function useMediaPlaying() {
  useSyncExternalStore(subscribeMediaPlayback, getMediaPlaybackSnapshot, () => 0);
  return active.size > 0;
}

/** Spread onto a <video> to pause API polling for as long as it is playing. */
export function usePlaybackReporter(id: string) {
  useEffect(() => () => setMediaPlaying(id, false), [id]);

  return useMemo(
    () => ({
      onPlay: () => setMediaPlaying(id, true),
      onPlaying: () => setMediaPlaying(id, true),
      onPause: () => setMediaPlaying(id, false),
      onEnded: () => setMediaPlaying(id, false),
      onEmptied: () => setMediaPlaying(id, false),
      onAbort: () => setMediaPlaying(id, false),
      onError: () => setMediaPlaying(id, false),
    }),
    [id],
  );
}
