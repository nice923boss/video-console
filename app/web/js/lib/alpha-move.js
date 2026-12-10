// Moving a see-through clip (a p5 card rendered as a transparent WebM, usually the whole 1920x1080 frame at
// x 0, y 0, w 1) in the preview without rendering it again: only its overlay x and y change. These helpers read
// what of its picture is visible from its pixels' alpha, and work out where it goes. The DOM side is
// components/player-move.js.
import { hasKeys } from "./keyframes.js";

export const ALPHA_MIN = 24; // alpha (0..255) from which a pixel counts as visible
export const LIMIT = 4; // overlay x and y stay within ±4 frames, as the properties panel keeps them

const visible = (rgba, i, min) => rgba[i * 4 + 3] >= min;

// rgba: w*h RGBA pixels (ImageData.data). The box around the visible pixels as fractions of the picture
// {x0, y0, x1, y1}, or null when none is visible.
export function alphaBounds(rgba, w, h, min = ALPHA_MIN) {
  let x0 = w;
  let y0 = h;
  let x1 = -1;
  let y1 = -1;
  for (let y = 0; y < h; y += 1) {
    for (let x = 0; x < w; x += 1) {
      if (!visible(rgba, y * w + x, min)) continue;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      if (y > y1) y1 = y;
    }
  }
  if (x1 < 0) return null;
  return { x0: x0 / w, y0: y0 / h, x1: (x1 + 1) / w, y1: (y1 + 1) / h };
}

// Whether (fx, fy), fractions of the picture, lands on a visible pixel or within `reach` pixels of one, so thin
// strokes of text can still be taken hold of.
export function hitsAlpha(rgba, w, h, fx, fy, reach = 2, min = ALPHA_MIN) {
  if (!(fx >= 0 && fx < 1 && fy >= 0 && fy < 1)) return false;
  const cx = Math.floor(fx * w);
  const cy = Math.floor(fy * h);
  for (let y = Math.max(0, cy - reach); y <= Math.min(h - 1, cy + reach); y += 1) {
    for (let x = Math.max(0, cx - reach); x <= Math.min(w - 1, cx + reach); x += 1) {
      if (visible(rgba, y * w + x, min)) return true;
    }
  }
  return false;
}

// Frame pixels one arrow key press moves the clip: 1, or 10 with Shift.
export const nudgePixels = (shift) => (shift ? 10 : 1);

const keep = (v) => Math.round(Math.min(LIMIT, Math.max(-LIMIT, v)) * 1e6) / 1e6;

// {x, y} after moving (dx, dy) fractions of the frame from (x, y).
export const movedTo = (x, y, dx, dy) => ({ x: keep(Number(x) + dx), y: keep(Number(y) + dy) });

// {x, y} after an arrow key moved the clip (dx, dy) whole pixels of a width x height frame. It starts from the
// nearest whole pixel: the project keeps x and y to 4 decimals (0.38 px of a 4K frame), so stepping from the stored
// fraction would drift a little with every press. An axis the key does not move stays exactly where it was.
const stepped = (v, d, size) => (d ? keep((Math.round(Number(v) * size) + d) / size) : Number(v));
export const nudgedTo = (x, y, dx, dy, width, height) => ({ x: stepped(x, dx, width), y: stepped(y, dy, height) });

// overlay.update patch putting the clip back at 0, 0, its frame's top-left corner, where a full-frame card was
// rendered. Keyframes lose their x and y, and a key left with nothing else is dropped.
export function resetPatch(item) {
  if (!hasKeys(item, "x") && !hasKeys(item, "y")) return { x: 0, y: 0 };
  const keyframes = (item.keyframes || [])
    .map(({ x, y, ...rest }) => rest)
    .filter((k) => Object.keys(k).some((f) => f !== "t"));
  return { x: 0, y: 0, keyframes };
}

// The offset in frame pixels, signed: {x: "+120", y: "−40"}.
export function offsetText(x, y, width, height) {
  const sign = (v) => {
    const n = Math.round(v);
    return n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0";
  };
  return { x: sign(Number(x) * width), y: sign(Number(y) * height) };
}

// The id of the overlay the preview may drag (sel: the store's editSel): a selected transparent video clip (a p5
// title card or another alpha clip) that is not a 滿版 or name card clip; null otherwise.
export function movableCard(project, sel) {
  if (!project || !sel || sel.type !== "overlay") return null;
  const item = (project.overlays || []).find((o) => o.id === sel.id);
  const media = item && (project.media || {})[item.mediaId];
  if (!media || media.kind !== "video" || media.namecard || !(media.alphaCodec || media.p5)) return null;
  return item.full || item.disabled ? null : item.id;
}
