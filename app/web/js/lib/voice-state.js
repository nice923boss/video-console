// Whether a caption's voice-over still matches its line (VOICE_STATES), and what a voice job says for it,
// as vc/voice.py works it out: a caption of its own, or a span of captions said as one line (AU-16). No DOM here,
// so node tests can load it (tests/test_voice_span_js.py); voice.js re-exports all of it.
export const VOICE_STATES = {
  queued: { label: "配音排隊中", tone: "info" },
  blank: { label: "沒有文字", tone: "neutral" },
  unassigned: { label: "未指定人物", tone: "neutral" },
  novoice: { label: "人物未設定聲音", tone: "warn" },
  none: { label: "未配音", tone: "neutral" },
  stale: { label: "需要重新生成", tone: "warn" },
  ready: { label: "已配音", tone: "ok" },
};

export const isVoai = (member) => !!member && member.engine === "voai";

export const castMember = (project, id) => (id ? (project.cast || []).find((m) => m.id === id) || null : null);
export const sourceOf = (project, clip) => (((project.media || {})[clip.mediaId] || {}).source) || {};
// The voice-over of a caption: its own clip, or the span clip (AU-16) that says it along with its neighbours.
export const voiceClip = (project, capId) => (project.audio || []).find((a) => a.captionId === capId)
  || (project.audio || []).find((a) => (sourceOf(project, a).captionIds || []).includes(capId)) || null;
// The captions of the span voice-over covering capId, in time order; null when it has a line of its own.
export function voiceSpan(project, capId) {
  const clip = voiceClip(project, capId);
  const ids = clip ? sourceOf(project, clip).captionIds : null;
  if (!ids || ids.length < 2) return null;
  return (project.captions || []).filter((c) => ids.includes(c.id)).sort((a, b) => Number(a.start) - Number(b.start));
}

// What a voice job says, as voice.py said / span_piece / join_pieces work it out: a caption's 念法 when it has
// one, else its text; inside a span, a space between two hanzi is read as a comma (the spacing around latin words
// and digits stays a space) and pieces that do not end in punctuation are joined by commas, except after a 念法,
// which is said as written (one ending without punctuation runs on into the next caption's words).
const SPACES = /[ \u3000]+/g;
const PHRASE_GAP = /(?<=[\u3400-\u9fff\uf900-\ufaff])[ \u3000]+(?=[\u3400-\u9fff\uf900-\ufaff])/g;
const STOPS = "，。！？、；：,.!?;:…";
const CLOSERS = /[」』）)】》"”’]+$/;
export const saidText = (cap) => (cap.say || "").trim() || (cap.text || "").trim();
const spanPiece = (cap) => (cap.say || "").trim()
  || (cap.text || "").trim().replace(PHRASE_GAP, "，").replace(SPACES, " ");
const endsPhrase = (text) => {
  const bare = text.replace(CLOSERS, "");
  return !bare || STOPS.includes(bare[bare.length - 1]);
};
export function spanText(caps) {
  let text = "", runOn = false;
  for (const cap of caps) {
    const piece = spanPiece(cap);
    if (!piece) continue;
    if (text && !runOn && !endsPhrase(text)) text += "，";
    text += piece;
    runOn = Boolean((cap.say || "").trim());
  }
  return text;
}
// An Audio8Voice member's optional reading (voice.py READING): 語氣變化, 句間停頓, 逗號停頓, 音高, 高頻, 響度.
export const READING = ["temperature", "pause", "comma", "pitch", "treble", "loudness"];

export const isActive = (j) => j.status === "queued" || j.status === "running";

// One of VOICE_STATES' keys. A voice-over is stale once the line (or its 念法, or any caption of its span), the
// speaker or the speaker's engine, voice, VoAI style and model, speed or Audio8Voice reading differ from what it
// was generated from.
export function voiceState(project, cap, jobs = []) {
  const span = voiceSpan(project, cap.id);
  const mine = (id) => id === cap.id || (!!span && span.some((c) => c.id === id));
  if (jobs.some((j) => j.kind === "voice" && j.pid === project.id && isActive(j) && j.payload
    && (mine(j.payload.captionId) || mine(j.payload.through)))) {
    return "queued";
  }
  const text = (cap.text || "").trim();
  if (!text) return "blank";
  // a caption without a speaker inside a span is said by the span's speaker (voice.py voice_line)
  const member = castMember(project, cap.speaker || (span && (span.find((c) => c.speaker) || {}).speaker));
  if (!member) return "unassigned";
  if (!member.voice || (isVoai(member) && (!member.style || !member.model))) return "novoice";
  const clip = voiceClip(project, cap.id);
  if (!clip) return "none";
  const src = sourceOf(project, clip);
  const reading = READING.every((k) => (src[k] ?? null) === (isVoai(member) ? null : member[k] ?? null));
  const same = src.text === (span ? spanText(span) : saidText(cap)) && src.castId === member.id && src.voice === member.voice
    && Number(src.speed) === Number(member.speed ?? 1) && reading
    && (src.backend || "audio8voice") === (isVoai(member) ? "voai" : "audio8voice")
    && (src.style || "") === (member.style || "") && (src.model || "") === (member.model || "");
  return same ? "ready" : "stale";
}
