// AI voice-over: the Audio8Voice (local) and VoAI (cloud) catalogs the cast editor picks from, whether
// a caption's voice-over still matches its line, and submitting voice jobs (one per caption, or one per span
// of captions said as one line, AU-16; Audio8Voice runs on the ComfyUI lane, VoAI on its own cloud lane).
import { api } from "./api.js";
import { getState, setState } from "./store.js";
import { submitJob, submitBatch } from "./jobs-actions.js";
import { newId } from "./format.js";
import { dbToGain } from "../dialogs/import-gain.js";
import { toast, toastError } from "../components/toast.js";
import { VOICE_STATES, isVoai, castMember, sourceOf, voiceClip, voiceSpan, saidText, spanText, READING, isActive, voiceState }
  from "./voice-state.js";

export { VOICE_STATES, isVoai, castMember, voiceClip, voiceSpan, saidText, spanText, READING, voiceState };

const NO_VOAI = { configured: false, online: false, error: "", models: [] };

// Offline is a normal state shown in the cast editor, not an error toast. refresh re-reads the VoAI
// speaker list instead of the server's 10-minute cache.
export async function loadVoices(refresh = false) {
  setState((s) => ({ voice: { ...(s.voice || {}), loading: true } }));
  const voaiReq = api.get(`/api/voice/voai${refresh === true ? "?refresh=1" : ""}`)
    .catch((err) => ({ ...NO_VOAI, error: err.message }));
  const status = await api.get("/api/voice/status").catch((err) => ({ online: false, error: err.message }));
  let voices = [];
  let presets = [];
  let error = status.online ? "" : status.error || "連不到 Audio8Voice";
  if (status.online) {
    try {
      ({ voices, presets } = await api.get("/api/voice/voices"));
    } catch (err) {
      error = err.message;
    }
  }
  const voai = await voaiReq;
  setState((s) => ({ voice: { ...(s.voice || {}), loading: false, status, voices, presets, error, voai } }));
  if (!status.online && status.launchable && !autoStarted) {
    autoStarted = true;  // once per page: after that the user presses the button, so closing it sticks
    startAudio8Voice();
  }
}

let autoStarted = false;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Start Audio8Voice on this machine (voice.py start) and wait until its model is loaded (about 20 s), showing
// its own status line meanwhile; then read the voices again.
export async function startAudio8Voice() {
  if ((getState().voice || {}).starting) return;
  const note = (startNote) => setState((s) => ({ voice: { ...(s.voice || {}), starting: true, startNote } }));
  note("啟動中");
  try {
    await api.post("/api/voice/start", {});
    for (const until = Date.now() + 300000; Date.now() < until;) {
      await sleep(2000);
      const st = await api.get("/api/voice/status").catch(() => null);
      if (st && st.online && (st.ready !== false || String(st.status || "").startsWith("載入失敗"))) break;
      note(st && st.online ? st.status || "載入模型中" : "啟動中");
    }
  } catch (err) {
    toastError(err, "無法啟動 Audio8Voice");
  }
  setState((s) => ({ voice: { ...(s.voice || {}), starting: false, startNote: "" } }));
  await loadVoices();
}

// Where a caption should end to cover a voice-over `length` seconds long (AU-12, as voice.py voice_end does
// after a voice job): the voice's end, but never past the start of the next caption.
export function voiceEnd(project, cap, length) {
  const later = (project.captions || []).filter((c) => c.id !== cap.id && c.start >= cap.start).map((c) => c.start);
  return Math.round(Math.max(cap.end, Math.min(cap.start + length, ...later)) * 1000) / 1000;
}

// AU-14: ops putting a voice-over from the project trash back on its caption, as a voice job would; the one
// it replaces goes to the trash (voice.py replace_ops). It keeps the replaced clip's volume, or takes the
// speaker's (VoAI 6 dB up) when the line has none.
export function restoreVoiceOps(project, media, cap) {
  const audio = project.audio || [];
  const ids = [cap.id, ...((media.source || {}).captionIds || [])];
  const old = audio.filter((a) => ids.includes(a.captionId) || (sourceOf(project, a).captionIds || []).some((i) => ids.includes(i)));
  const out = [];
  for (const clip of old) {
    out.push({ op: "audio.delete", id: clip.id });
    const m = (project.media || {})[clip.mediaId] || {};
    const shared = audio.some((a) => a.mediaId === m.id && !old.includes(a));
    if (["audio8voice", "voai"].includes((m.source || {}).backend) && !shared) {
      out.push({ op: "media.update", id: m.id, patch: { trashed: true } });
    }
  }
  const member = castMember(project, (media.source || {}).castId) || {};
  const own = Number(member.volume ?? 1) * ((media.source || {}).backend === "voai" ? dbToGain(6) : 1);
  const volume = old.length ? Number(old[0].volume ?? 1) : Math.round(Math.min(4, own) * 10000) / 10000;
  out.push({ op: "media.update", id: media.id, patch: { trashed: false } },
    { op: "audio.add", item: { id: newId("a"), mediaId: media.id, name: media.name, start: cap.start, volume, captionId: cap.id } });
  const end = voiceEnd(project, cap, Number(media.duration || 0));
  if (end > cap.end + 1e-3 && ids.length === 1) out.push({ op: "caption.update", id: cap.id, patch: { end } });
  return out;
}


// A voice's first line also waits for Audio8Voice to transcribe its reference clip (about 30 s, 180 s
// with the GPU busy). Picking a voice queues that on the ComfyUI lane right away instead, in the
// background; the server skips voices Audio8Voice already has ready.
export function prepareVoice(id) {
  const { pid, voice } = getState();
  const known = ((voice && voice.voices) || []).find((v) => v.id === id);
  if (!pid || !id || (known && known.prepared)) return;
  api.post("/api/voice/prepare", { pid, voice: id }).catch((err) => toastError(err, "無法先準備聲音"));
}

export const prepareJob = (jobs, voiceId) => (voiceId
  ? jobs.find((j) => j.kind === "voice" && isActive(j) && j.payload && j.payload.prepare === voiceId) || null
  : null);

export function generateVoices(captionIds) {
  const { pid, project } = getState();
  if (!pid || !captionIds.length) return null;
  if (project) {  // a span is one job, however many of its captions are asked for
    const seen = new Set();
    captionIds = captionIds.filter((id) => {
      const key = (voiceSpan(project, id) || [{ id }])[0].id;
      return !seen.has(key) && seen.add(key);
    });
  }
  if (captionIds.length === 1) return submitJob("voice", null, { captionId: captionIds[0] });
  return submitBatch(captionIds.map((captionId) => ({ kind: "voice", pid, shotId: null, payload: { captionId } })));
}

// AU-16: the captions from the earliest to the latest of ids said as one line by one voice job, the
// captions after the first moved to where the voice says them.
export function voiceSpanJob(project, ids) {
  const caps = (project.captions || []).filter((c) => ids.includes(c.id)).sort((a, b) => Number(a.start) - Number(b.start));
  if (caps.length < 2) return null;
  return submitJob("voice", null, { captionId: caps[0].id, through: caps[caps.length - 1].id });
}

// Every caption with a speaker whose voice-over is missing or stale.
export function generateMissing() {
  const { project, jobs } = getState();
  if (!project) return null;
  const captions = project.captions || [];
  const ids = captions.filter((c) => ["none", "stale"].includes(voiceState(project, c, jobs))).map((c) => c.id);
  if (ids.length) return generateVoices(ids);
  const unassigned = captions.filter((c) => voiceState(project, c, jobs) === "unassigned").length;
  toast(unassigned
    ? `沒有可以生成的配音：${unassigned} 句字幕還沒指定人物，請在字幕屬性選擇人物`
    : "沒有需要生成的配音，全部都是最新的", { duration: 3200 });
  return null;
}
