// The stems behind the 降噪 / 去回音 / 聲道 of the audio clips and of the shots' own sound (voiceclean.ensure_stems),
// asked for again whenever a clip's settings, trim or file change. The store keeps per clip (an audio clip's id, or
// the shot's for its own sound) voiceStems[id] = {key, made, stems, busy, progress, what, error}:
// stems are the last ones finished and made the settings they were made for, so the preview keeps playing them
// while a trim within their padding is checked, and plays the source as it is once the settings moved on.
// progress (0 to 1, null until the first report) is how far the pass got, from the server's "voice-clean" events
// (lib/events.js); what names the effects it makes (passLabel) for the panel's status and the player's badge.
import { api } from "./api.js";
import { getState, setState } from "./store.js";
import { audioMedia } from "./sequence.js";
import { passParams } from "./voice-mix.js";
import { toastError } from "../components/toast.js";

export const stemsParams = (media, item) => JSON.stringify([media ? media.file : "", passParams(item)]);

// The effects the pass of a clip makes, as the status names them: 降噪、去回音、所選聲道 or 混成單聲道 (empty when none).
export function passLabel(item) {
  const p = passParams(item);
  if (!p) return "";
  return [p.sample && "降噪", p.echo && "去回音", p.channel && (p.channel.mono ? "混成單聲道" : "所選聲道")].filter(Boolean).join("、");
}

// Whether the preview plays the clip from its last stems: they were made for the settings it has now (a trim
// past their padding is being made again), as player-media.js and player-audio.js check; else it plays the source.
export const playsLast = (entry) => !!entry.stems && entry.made === JSON.parse(entry.key)[0];

// Whether a pass of the clip shows as running: the preview plays the source meanwhile, or the pass reported progress
// (checking a trim within the last stems' padding comes back at once, and those stems play throughout).
export const showsBusy = (entry) => !!entry.busy && (entry.progress != null || !playsLast(entry));

// The player's badge while passes run: what they make, how far they got and what plays meanwhile ("" when none).
export function busyNote(stems) {
  const busy = Object.values(stems || {}).filter(showsBusy);
  if (!busy.length) return "";
  const done = busy.some((e) => e.progress != null)
    ? ` ${Math.round((busy.reduce((n, e) => n + (e.progress || 0), 0) / busy.length) * 100)}%` : "";
  const what = busy.length === 1 ? busy[0].what : `${busy.length} 段聲音`;
  return `${what}處理中${done}，${busy.every(playsLast) ? "先播放上次處理好的聲音" : "完成前播放原音"}`;
}

// A "voice-clean" event: how far the pass of clip id of project pid got.
export function stemsProgress({ pid, id, progress }) {
  setState((s) => {
    const cur = s.pid === pid && (s.voiceStems || {})[id];
    if (!cur || !cur.busy || cur.progress === progress) return null;
    return { voiceStems: { ...s.voiceStems, [id]: { ...cur, progress } } };
  });
}

// A sequence clip plays a sound of its own, which takes the same settings as an audio clip.
export const hasOwnSound = (clip) => clip.source === "video" && !!clip.take.hasAudio && !clip.shot.audioDetached;

// That sound as the audio clip the stems pass, the remix and the 聲道 / 降噪 / 去回音 / 壓縮器 panel take (mirror of
// voiceclean.shot_sound): the shot's id, its version's file and range, and the shot's settings.
export const shotSound = (clip) => ({
  id: clip.shot.id, takeId: clip.take.id, start: clip.start, in: clip.in, out: clip.out, speed: clip.speed || 1,
  channel: clip.shot.channel || null, denoise: clip.shot.denoise || null, dereverb: clip.shot.dereverb || null,
  comp: clip.shot.comp || null,
});

function settle(pid, id, key, patch) {
  setState((s) => {
    const cur = s.pid === pid && (s.voiceStems || {})[id];
    if (!cur || cur.key !== key) return null;
    return { voiceStems: { ...s.voiceStems, [id]: { ...cur, ...patch } } };
  });
}

function fetchStems(pid, id, key, made) {
  api.post(`/api/projects/${encodeURIComponent(pid)}/voice-clean`, { id })
    .then((res) => settle(pid, id, key, { made, stems: res.stems, busy: false, error: "" }))
    .catch((err) => {
      if (err.status === 499) return; // a newer request for this clip took over
      settle(pid, id, key, { busy: false, error: err.message || String(err) });
      toastError(err, "降噪／去回音處理失敗");
    });
}

export function requestStems(project, clips) {
  const was = getState().voiceStems || {};
  const next = {};
  let changed = false;
  const sounds = [...(project.audio || []).map((item) => [item, audioMedia(project, item)]),
    ...clips.filter((c) => hasOwnSound(c) && !c.shot.disabled).map((c) => [shotSound(c), c.take])];
  for (const [item, media] of sounds) {
    if (!media || !passParams(item)) continue;
    const made = stemsParams(media, item);
    const key = JSON.stringify([made, item.in ?? 0, item.out ?? null]);
    const old = was[item.id];
    if (old && old.key === key) {
      next[item.id] = old;
      continue;
    }
    next[item.id] = { key, made: old ? old.made : "", stems: old ? old.stems : null, busy: true, progress: null,
      what: passLabel(item), error: "" };
    changed = true;
    fetchStems(project.id, item.id, key, made);
  }
  if (changed || Object.keys(was).length !== Object.keys(next).length) setState({ voiceStems: next });
}
