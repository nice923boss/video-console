// The colour around a shrunk 滿版 slide (fullFit, fullBg): found on the slide's own edges, or picked on screen.
import { fileUrl } from "./format.js";

export const SHRINK_FIT = 0.86; // as the Owner's caption-safe slides: about 150 px left below on 1080p

const SAMPLE_W = 320; // the picture is read at this width; a slide's background is large and flat
const BAND = 0.03; // share of each side read as its edge

// The commonest colour along a picture's edges, averaged within its 32-level bin: a slide's background, not the
// average of its edges (a logo or a stripe in one corner would shift that). Mirrors edge_color in the
// course-video-edit skill (course_edit.py).
export function edgeColor(img) {
  const scale = Math.min(1, SAMPLE_W / (img.naturalWidth || img.width || SAMPLE_W));
  const w = Math.max(8, Math.round((img.naturalWidth || img.width) * scale));
  const h = Math.max(8, Math.round((img.naturalHeight || img.height) * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(img, 0, 0, w, h);
  const px = ctx.getImageData(0, 0, w, h).data;
  const bx = Math.max(1, Math.round(w * BAND));
  const by = Math.max(1, Math.round(h * BAND));
  const bins = new Map();
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      if (x >= bx && x < w - bx && y >= by && y < h - by) continue;
      const i = (y * w + x) * 4;
      if (px[i + 3] < 128) continue; // transparent edge: no colour of its own
      const key = ((px[i] >> 3) << 10) | ((px[i + 1] >> 3) << 5) | (px[i + 2] >> 3);
      const b = bins.get(key) || { n: 0, r: 0, g: 0, b: 0 };
      bins.set(key, { n: b.n + 1, r: b.r + px[i], g: b.g + px[i + 1], b: b.b + px[i + 2] });
    }
  }
  let best = null;
  for (const b of bins.values()) if (!best || b.n > best.n) best = b;
  return best ? toHex(best.r / best.n, best.g / best.n, best.b / best.n) : null;
}

function toHex(r, g, b) {
  return `#${[r, g, b].map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error(`讀不到圖片：${src}`));
    img.src = src;
  });
}

// The background colour of an overlay's picture (an image, or a video's thumbnail); null when it has none.
export async function mediaBackdrop(pid, media) {
  const path = media && (media.kind === "image" ? media.file : media.thumb);
  if (!path) return null;
  return edgeColor(await loadImage(fileUrl(pid, path)));
}

export const canPickScreen = typeof window !== "undefined" && "EyeDropper" in window;

// A colour picked anywhere on screen with the browser's eyedropper; null when the user backs out (Esc).
export async function pickScreenColor() {
  try {
    const { sRGBHex } = await new window.EyeDropper().open();
    return sRGBHex.startsWith("#") ? sRGBHex.toLowerCase() : rgbToHex(sRGBHex);
  } catch (err) {
    if (err && err.name === "AbortError") return null;
    throw err;
  }
}

function rgbToHex(text) {
  const m = String(text).match(/(\d+)\D+(\d+)\D+(\d+)/);
  return m ? toHex(Number(m[1]), Number(m[2]), Number(m[3])) : null;
}
