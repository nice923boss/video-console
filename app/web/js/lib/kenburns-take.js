// A shot's camera-move video (運鏡動畫, localjobs._run_kenburns) is the picture already cropped and moved into the
// frame: nothing lies outside it, so moving, shrinking or turning that clip in the edit tab shows black edges.
// Reframing means making the move again from the picture with other numbers. These read the numbers the current
// video was made with (the take's params), so the 運鏡動畫 fields start from them instead of the defaults.

import { frameQuad, fullTransform, homography, isIdentity } from "./transform.js";

const HAND_NUMBERS = ["amount", "speed", "rotation", "seed"];

// The take's move ({preset, frame | from, to, ...}), or null when the video did not come from 運鏡動畫.
export function kenburnsMove(take) {
  const src = take && take.source;
  const p = take && take.params;
  if (!src || src.tool !== "kenburns" || !p || !p.preset) return null;
  return p;
}

const framing = (base, got) => ({ ...base, ...(got && typeof got === "object" ? got : {}) });

// Start values for the shot tool's 運鏡動畫: {preset, frames, hand}; preset is null when the video is not a move,
// and a part the take does not record keeps its default (defaults = {frames: {from, to}, hand: {frame, ...}}).
export function kenburnsFields(take, defaults) {
  const p = kenburnsMove(take);
  if (!p) return { preset: null, frames: defaults.frames, hand: defaults.hand };
  const frames = p.from && p.to
    ? { from: framing(defaults.frames.from, p.from), to: framing(defaults.frames.to, p.to) } : defaults.frames;
  let hand = defaults.hand;
  if (p.frame) {
    hand = { ...defaults.hand, frame: framing(defaults.hand.frame, p.frame) };
    for (const k of HAND_NUMBERS) if (p[k] != null) hand[k] = p[k];
  }
  return { preset: p.preset, frames, hand };
}

const num = (v, digits) => String(Math.round(Number(v) * 10 ** digits) / 10 ** digits);
const where = (f) => `中心 ${num(f.x, 3)}、${num(f.y, 3)}，縮放 ${num(f.zoom, 2)}×`;

// One line on what the move holds, for the edit tab's note: "模擬手持（中心 0.5、0.45，縮放 1.15×）".
export function moveSummary(p, label = null) {
  if (!p) return "";
  const name = label || p.preset;
  if (p.frame) return `${name}（${where(p.frame)}）`;
  if (p.from && p.to) return `${name}（起點${where(p.from)}；終點${where(p.to)}）`;
  return name;
}

// Whether a clip transform uncovers part of the w x h frame: after the move, turn, scale, trim and distort, some
// corner of the frame no longer lies on the picture. Scaling up and moving a little stays covered (a crop in).
export function opensEdges(t, w = 1920, h = 1080) {
  if (isIdentity(t)) return false;
  const f = fullTransform(t);
  const [a, b, c, d, e, g, p, q] = homography(frameQuad(f, w, h));
  const at = (u, v) => {
    const z = p * u + q * v + 1;
    return [(a * u + b * v + c) / z, (d * u + e * v + g) / z];
  };
  const { l, r, t: top, b: bottom } = f.crop;
  const shown = [at(l, top), at(1 - r, top), at(1 - r, 1 - bottom), at(l, 1 - bottom)];
  // the picture's quad turns one way round; every frame corner must sit on its inner side of each edge
  const cross = (o, s1, pt) => (s1[0] - o[0]) * (pt[1] - o[1]) - (s1[1] - o[1]) * (pt[0] - o[0]);
  const sign = Math.sign(cross(shown[0], shown[1], shown[2])) || 1;
  const tol = 0.5; // half a pixel
  return [[0, 0], [w, 0], [w, h], [0, h]].some((pt) => shown.some((o, i) => {
    const s1 = shown[(i + 1) % 4];
    return sign * cross(o, s1, pt) / Math.hypot(s1[0] - o[0], s1[1] - o[1]) < -tol;
  }));
}
