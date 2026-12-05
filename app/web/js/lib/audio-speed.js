// Speed of an audio clip: the same piece of its file (in .. out) plays faster or slower, its pitch kept (the export's
// atempo chain, the preview's audio copy at that speed or the element's playbackRate). Its length on the timeline
// changes by old / new speed; on a music track it stops short of the next clip there by moving the out point, while
// the voice rows pack themselves and never stop it. Volume keyframes (seconds into the clip) stretch with it.
import { round } from "./format.js";
import { audioLength, audioMedia, audioSpeed, audioTrack, VOICE_TRACK } from "./sequence.js";
import { edgeRoom } from "./track-fit.js";
import { splitKeys } from "./keyframes.js";

export const AUDIO_SPEEDS = [0.5, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 2];
export const MIN_SPEED = 0.25;
export const MAX_SPEED = 4;
const MIN_LEN = 0.1;

// { patch, cut } for audio.update: cut is true when the clip came out shorter than its piece of the file at the new
// speed (it would have run into the next clip on its music track), else false.
export function audioSpeedPatch(project, item, speed) {
  const media = audioMedia(project, item);
  const old = audioSpeed(item);
  const next = round(Math.min(MAX_SPEED, Math.max(MIN_SPEED, Number(speed) || 1)), 4);
  const start = Number(item.start || 0);
  const len = audioLength(item, media);
  const want = (len * old) / next;
  const row = audioTrack(item);
  const taken = row === VOICE_TRACK ? [] : (project.audio || [])
    .filter((a) => a.id !== item.id && audioTrack(a) === row)
    .map((a) => ({ s: Number(a.start || 0), e: Number(a.start || 0) + audioLength(a, audioMedia(project, a)) }));
  const room = edgeRoom(start, start + len, taken).hi - start;
  const cut = want > room + 1e-3;
  const length = Math.max(MIN_LEN, cut ? room : want);
  const keys = item.keyframes || [];
  let keyframes = keys.map((k) => ({ ...k, t: round((Number(k.t) * old) / next, 3) }));
  if (cut && keyframes.some((k) => k.t > length + 1e-3)) keyframes = splitKeys({ keyframes }, length)[0];
  const patch = { speed: next, ...(cut ? { out: round(Number(item.in || 0) + length * next, 3) } : {}),
    ...(keys.length ? { keyframes } : {}) };
  return { patch, cut };
}
