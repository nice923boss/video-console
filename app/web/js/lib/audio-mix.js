// Web Audio mix for the preview: every sounding element goes through its own gain into one stereo bus.
// The bus feeds the level meters before the player volume (so they show the mix as export.py renders it)
// and the speakers after it. Gains above 1 (+dB) are heard here, which element.volume cannot do.
// Elements of one timeline row share a track bus between their gain and the mix, so each row has its own
// level (MX-02). The mix also feeds the loudness meter (loudness-worklet.js, MX-01). A clip with 壓縮器 on goes
// through compressor-worklet.js before its gain (compSlot).
// One context for the page; it is created on first playback, since browsers start it only after a gesture. It runs
// at 48 kHz, the rate the export mixes at and the preview's sound copies are made at (PB-01).
import { LOW_HZ, HIGH_HZ, BASS_HZ, BODY_HZ, BODY_Q, TONE_HZ } from "./voice-mix.js";

const FFT = 2048;
const TRACK_FFT = 1024;
const SMOOTH = 0.01; // seconds; a gain change ramps this fast instead of clicking
const QUIET = 1e-8; // mean square below this (-80 dB) is silence for the correlation
const LP_Q_DB = 20 * Math.log10(Math.SQRT1_2); // Butterworth; a Web Audio low pass takes its Q in dB

let ctx = null;
let bus = null;
let monitor = null;
let analysers = null;
let monitorGain = 1;
let loudnessNode = null;
let loudness = null; // the worklet's latest reading
let compLoad = null; // the compressor worklet module loading
let compReady = false;
const reductions = new Map(); // clip id -> {db, at}: the compressor's latest gain reduction, for the meter
const routes = new WeakMap(); // element -> {src, gain, value, track, c, voice, comp}
const trackBuses = new Map(); // row key -> {input, analysers}
const outRouters = new Map(); // `${row}|${output}` -> the node that puts a sound on one side (outputInto)
const bufs = [new Float32Array(FFT), new Float32Array(FFT)];
const trackBuf = new Float32Array(TRACK_FFT);

function splitInto(node, size) {
  const split = ctx.createChannelSplitter(2);
  node.connect(split);
  return [0, 1].map((ch) => {
    const a = ctx.createAnalyser();
    a.fftSize = size;
    split.connect(a, ch);
    return a;
  });
}

function startLoudness() {
  if (!ctx.audioWorklet || typeof AudioWorkletNode === "undefined") return;
  ctx.audioWorklet.addModule(new URL("./loudness-worklet.js", import.meta.url)).then(() => {
    loudnessNode = new AudioWorkletNode(ctx, "vc-loudness",
      { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], channelCount: 2, channelCountMode: "explicit" });
    loudnessNode.port.onmessage = (e) => { loudness = e.data; };
    bus.connect(loudnessNode);
    loudnessNode.connect(ctx.destination); // its output stays silent; being connected keeps it running everywhere
  }).catch((err) => console.warn("無法啟動響度表", err));
}

function ensure() {
  if (ctx) return ctx;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  ctx = new AC({ sampleRate: 48000 });
  bus = ctx.createGain();
  bus.channelCount = 2;
  bus.channelCountMode = "explicit";
  bus.channelInterpretation = "speakers";
  analysers = splitInto(bus, FFT);
  monitor = ctx.createGain();
  monitor.gain.value = monitorGain;
  bus.connect(monitor);
  monitor.connect(ctx.destination);
  startLoudness();
  loadComp(); // ready before the first clip with 壓縮器 plays
  return ctx;
}

function trackBus(key) {
  let t = trackBuses.get(key);
  if (!t) {
    const input = ctx.createGain();
    input.channelCount = 2;
    input.channelCountMode = "explicit";
    input.channelInterpretation = "speakers";
    input.connect(bus);
    t = { input, analysers: splitInto(input, TRACK_FFT) };
    trackBuses.set(key, t);
  }
  return t;
}

// Called while playing: creates or resumes the context. True once elements can be routed through it.
export function wakeMix() {
  const c = ensure();
  if (!c) return false;
  if (c.state === "suspended") c.resume().catch(() => {});
  return c.state === "running";
}

function gainNode(value = 1) {
  const node = ctx.createGain();
  node.gain.value = value;
  return node;
}

function biquadNode(type, hz, q = null) {
  const node = ctx.createBiquadFilter();
  node.type = type;
  node.frequency.value = hz;
  if (q !== null) node.Q.value = q;
  return node;
}

// The remix of a stems element (voice-mix.js mixPlan, as voiceclean.mix_lines renders it for the export): its 3c
// channels are the source X, the denoised D and V, D with the echo taken out. Per side Y = gh*X + (gr-gh)*D +
// (1-gr)*V + (gm-gh)*LP4k(X-D) + (gl-gm)*LP250(X-D), then the EQ; one picked channel (c 1) plays on both sides.
// The gains start at 0 and are set by tuneVoice.
export function buildVoice(src, out, c) {
  const split = ctx.createChannelSplitter(3 * c);
  src.connect(split);
  const merge = ctx.createChannelMerger(2);
  const sides = [];
  for (let o = 0; o < c; o += 1) {
    const at = (stem) => stem * c + o;
    const pre = gainNode(); // Y before the EQ
    const [x, d, v] = [0, 1, 2].map((stem) => {
      const g = gainNode(0);
      split.connect(g, at(stem));
      g.connect(pre);
      return g;
    });
    const noise = gainNode(); // X - D
    const minusD = gainNode(-1);
    split.connect(noise, at(0));
    split.connect(minusD, at(1));
    minusD.connect(noise);
    const bands = [LOW_HZ, HIGH_HZ].map((hz) => {
      const lp = biquadNode("lowpass", hz, LP_Q_DB);
      const g = gainNode(0);
      noise.connect(lp);
      lp.connect(g);
      g.connect(pre);
      return g;
    });
    const eq = [biquadNode("lowshelf", BASS_HZ), biquadNode("peaking", BODY_HZ, BODY_Q), biquadNode("highshelf", TONE_HZ)];
    pre.connect(eq[0]);
    eq[0].connect(eq[1]);
    eq[1].connect(eq[2]);
    const removed = gainNode(); // X - Y before the EQ: what the cleanup takes out
    const minusPre = gainNode(-1);
    split.connect(removed, at(0));
    pre.connect(minusPre);
    minusPre.connect(removed);
    const fx = gainNode(0);
    const dry = gainNode(0);
    const delta = gainNode(0);
    eq[2].connect(fx);
    split.connect(dry, at(0));
    removed.connect(delta);
    for (const node of [fx, dry, delta]) {
      for (const side of c === 1 ? [0, 1] : [o]) node.connect(merge, 0, side);
    }
    sides.push({ x, d, v, bands, eq, fx, dry, delta });
  }
  merge.connect(out);
  return { c, merge, sides, key: "" };
}

// plan: mixPlan of the clip; monitor: what is heard, "fx" the cleaned sound, "dry" the source as it is (unity, not
// level-matched), "delta" only what the cleanup takes out.
export function tuneVoice(voice, plan, monitor) {
  const key = JSON.stringify([plan, monitor]);
  if (voice.key === key) return;
  const now = !voice.key;
  voice.key = key;
  const set = (param, value) => {
    if (now) param.value = value;
    else param.setTargetAtTime(value, ctx.currentTime, SMOOTH);
  };
  const db = Object.fromEntries(plan.eq.map(([kind, , gain]) => [kind, gain]));
  for (const s of voice.sides) {
    set(s.x.gain, plan.gh);
    set(s.d.gain, plan.gr - plan.gh);
    set(s.v.gain, 1 - plan.gr);
    set(s.bands[0].gain, plan.gl - plan.gm);
    set(s.bands[1].gain, plan.gm - plan.gh);
    s.eq.forEach((f) => set(f.gain, db[f.type] || 0));
    set(s.fx.gain, monitor === "fx" ? 1 : 0);
    set(s.dry.gain, monitor === "dry" ? 1 : 0);
    set(s.delta.gain, monitor === "delta" ? 1 : 0);
  }
}

// ---- 壓縮器 (compressor.js run by compressor-worklet.js)
function loadComp() {
  if (!compLoad) {
    compLoad = ctx.audioWorklet && typeof AudioWorkletNode !== "undefined"
      ? ctx.audioWorklet.addModule(new URL("./compressor-worklet.js", import.meta.url)).then(() => { compReady = true; })
      : Promise.reject(new Error("此瀏覽器不支援 AudioWorklet"));
    compLoad.catch((err) => console.warn("無法啟動壓縮器", err));
  }
  return compLoad;
}

// A compressor between input and output for the clip `id` with settings `comp`: input passes straight to output
// until the worklet module has loaded (or for good when it cannot), then through the worklet.
export function compSlot(input, output, comp, id) {
  const slot = { input, output, node: null, sent: "", comp, id, dead: false };
  input.connect(output);
  const swap = () => {
    if (slot.dead) return;
    const node = new AudioWorkletNode(ctx, "vc-compressor", {
      numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2],
      channelCount: 2, channelCountMode: "explicit", channelInterpretation: "speakers",
    });
    node.port.onmessage = (e) => { reductions.set(slot.id, { db: e.data, at: performance.now() }); };
    input.disconnect(output);
    input.connect(node);
    node.connect(output);
    slot.node = node;
    tuneComp(slot, slot.comp);
  };
  if (compReady) swap();
  else loadComp().then(swap, () => {});
  return slot;
}

// New settings for a slot; the worklet starts its compressor afresh only when they changed.
export function tuneComp(slot, comp) {
  slot.comp = comp;
  if (!slot.node) return;
  const sent = JSON.stringify(comp && comp.on ? comp : null);
  if (sent === slot.sent) return;
  slot.sent = sent;
  slot.node.port.postMessage(comp && comp.on ? comp : null);
}

export function dropComp(slot) {
  slot.dead = true;
  slot.input.disconnect();
  if (slot.node) {
    slot.node.port.postMessage("end");
    slot.node.disconnect();
  }
}

// The gain reduction (dB, <= 0) clip `id`'s compressor applies now, or null when it is not playing.
export function readReduction(id) {
  const r = reductions.get(id);
  return r && performance.now() - r.at < 300 ? r.db : null;
}

// An audio clip's 輸出聲道 (opfields.py AUDIO_FIELDS output): null plays it as it is; "left" / "right" mix it to mono
// on that side only, the other side silent; "mono" mixes it to mono on both sides. As export.py output_pan renders
// it: the mono sum is (L+R)/2, what a one-channel GainNode's speaker downmix gives. One router per row and side,
// shared by every sound going there (the routing is linear).
const SIDES = { left: [0], right: [1], mono: [0, 1] };

function outputInto(dest, key, output) {
  const sides = SIDES[output];
  if (!sides) return dest;
  const k = `${key}|${output}`;
  let r = outRouters.get(k);
  if (!r) {
    r = ctx.createGain();
    r.channelCount = 1;
    r.channelCountMode = "explicit";
    r.channelInterpretation = "speakers";
    const merge = ctx.createChannelMerger(2);
    for (const side of sides) r.connect(merge, 0, side);
    merge.connect(dest);
    outRouters.set(k, r);
  }
  return r;
}

// The context (null before the first playback) and where a sound of timeline row `track` joins the mix: the row's
// bus, or the mix itself for no row; through the router of its 輸出聲道 `output` when it has one. For the sample
// scheduler (components/player-audio.js).
export const mixContext = () => ctx;
export const mixInput = (track = "", output = null) =>
  (ctx ? outputInto(track ? trackBus(track).input : bus, track, output) : null);

// Sets an element's gain (linear, may exceed 1), routing it into the mix the first time, through the bus of
// timeline row `track`. False while the mix is not running and the element is not routed yet; the caller
// then uses element.volume instead. voice {channels, plan, monitor}: the element plays stems (voiceclean.py) of
// that many channels per stem, remixed by buildVoice; voice {comp, id} (channels 0 without stems): clip `id`'s
// 壓縮器 settings, applied after the remix. output: the clip's 輸出聲道 (mixInput).
export function routeGain(media, gain, track = "", voice = null, output = null) {
  let r = routes.get(media);
  if (!r) {
    if (!ctx || ctx.state !== "running") return false;
    const src = ctx.createMediaElementSource(media);
    const node = ctx.createGain();
    node.gain.value = gain;
    r = { src, gain: node, value: gain, track: null, out: null, c: -1, voice: null, comp: null };
    routes.set(media, r);
  }
  const c = voice ? voice.channels : 0;
  const comp = voice && voice.comp && voice.comp.on ? voice.comp : null;
  if (r.c !== c || !!r.comp !== !!comp) {
    r.src.disconnect();
    if (r.voice) r.voice.merge.disconnect();
    if (r.comp) dropComp(r.comp);
    const into = comp ? gainNode() : r.gain;
    r.voice = c ? buildVoice(r.src, into, c) : null;
    if (!c) r.src.connect(into);
    r.comp = comp ? compSlot(into, r.gain, comp, voice.id) : null;
    r.c = c;
  }
  if (r.voice) tuneVoice(r.voice, voice.plan, voice.monitor);
  if (r.comp) {
    r.comp.id = voice.id;
    tuneComp(r.comp, comp);
  }
  const out = SIDES[output] ? output : null;
  if (r.track !== track || r.out !== out) {
    if (r.track !== null) r.gain.disconnect();
    r.gain.connect(mixInput(track, out));
    r.track = track;
    r.out = out;
  }
  if (r.value !== gain) {
    r.value = gain;
    r.gain.gain.setTargetAtTime(gain, ctx.currentTime, SMOOTH);
  }
  return true;
}

// For elements that are being thrown away (an element can be routed only once in its life).
export function unroute(media) {
  const r = routes.get(media);
  if (!r) return;
  r.src.disconnect();
  if (r.voice) r.voice.merge.disconnect();
  if (r.comp) dropComp(r.comp);
  r.gain.disconnect();
  routes.delete(media);
}

// The player's own volume slider and mute: what reaches the speakers, not what the meters show.
export function setMonitor(level, muted) {
  monitorGain = muted ? 0 : level;
  if (monitor) monitor.gain.setTargetAtTime(monitorGain, ctx.currentTime, SMOOTH);
}

function peakOf(a, buf) {
  a.getFloatTimeDomainData(buf);
  let peak = 0;
  for (let i = 0; i < buf.length; i += 1) {
    const v = Math.abs(buf[i]);
    if (v > peak) peak = v;
  }
  return peak;
}

// Over the last ~40 ms: the peak sample level (linear) of the left and right channel, and how alike the two
// channels are (MX-09): +1 the same, 0 unrelated or one side silent, -1 opposite (cancels when played in mono);
// null when both are silent. Null without a running mix.
export function readMix() {
  if (!analysers || ctx.state !== "running") return null;
  const peaks = analysers.map((a, ch) => peakOf(a, bufs[ch]));
  const [l, r] = bufs;
  let lr = 0;
  let ll = 0;
  let rr = 0;
  for (let i = 0; i < FFT; i += 1) {
    lr += l[i] * r[i];
    ll += l[i] * l[i];
    rr += r[i] * r[i];
  }
  const quiet = QUIET * FFT;
  let corr = null;
  if (ll > quiet && rr > quiet) corr = lr / Math.sqrt(ll * rr);
  else if (ll > quiet || rr > quiet) corr = 0;
  return { peaks, corr };
}

// Peak level (linear, louder channel) of one timeline row over the last ~20 ms; null before it has sounded.
export function readTrackPeak(track) {
  const t = trackBuses.get(track);
  if (!t || ctx.state !== "running") return null;
  return Math.max(peakOf(t.analysers[0], trackBuf), peakOf(t.analysers[1], trackBuf));
}

// {momentary, shortTerm, integrated, truePeak} of the mix since the last reset, or null before the first reading.
export function readLoudness() {
  return loudness;
}

export function resetLoudness() {
  loudness = null;
  if (loudnessNode) loudnessNode.port.postMessage("reset");
}
