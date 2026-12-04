// Blur, mosaic, picture and text boxes (GR-12) over a shot's picture in the preview, after export.py's
// _mask_chains: a picture or text box shows the PNG the export lays over the frame (maskstickers.py). The box,
// blur radius and mosaic block are worked out in frame pixels by the same formulas. The preview blurs with a
// gaussian of the same spread as ffmpeg's two box passes, and its mosaic shows one pixel of each block where
// ffmpeg averages the block, so colours inside the blocks can differ slightly from the export.
// An erase box (erase.py) is rendered into a copy of the footage instead: once the shot plays a copy made with
// its current erase boxes they are drawn as nothing, until then as a dashed outline marked 待擦除.

export const MAX_MASKS = 8;
export const DEFAULT_MASK = { x: 0.4, y: 0.35, w: 0.2, h: 0.3, mode: "blur", strength: 0.5 };
export const STICKER_MODES = ["image", "text"];

// ---------------------------------------------------------------- erase boxes (erase.py)
export const isErase = (take) => !!(take && take.source && take.source.tool === "erase");
export const eraseMasks = (masks) => (masks || []).filter((m) => m.mode === "erase");

// What a render takes from the masks (erase.py snapshot).
const snapshot = (masks) => eraseMasks(masks).map((m) => ({ x: m.x, y: m.y, w: m.w, h: m.h, track: m.track || [] }));
const near = (a, b, tol) => Math.abs(Number(a) - Number(b)) <= tol;

// Whether two snapshots are the same boxes, within rounding (erase.py same_boxes).
export function sameErase(a, b) {
  if (a.length !== b.length) return false;
  return a.every((p, i) => {
    const q = b[i];
    if (!["x", "y", "w", "h"].every((k) => near(p[k], q[k], 1e-4))) return false;
    const tp = p.track || [], tq = q.track || [];
    return tp.length === tq.length && tp.every((r, j) => r.every((u, k) => near(u, tq[j][k], 2e-3)));
  });
}

// The output size and fit the boxes are read in (erase.py frame_of).
function frameOf(project) {
  const s = project.settings || {};
  return [Math.trunc(Number(s.width) || 1920), Math.trunc(Number(s.height) || 1080),
    s.fit === "cover" ? "cover" : "contain"];
}

// Whether the shot plays an erased copy (take: its video take) made with exactly its current erase boxes.
export function eraseBaked(project, shot, take) {
  const src = (isErase(take) && take.source) || null;
  if (!src || !Array.isArray(src.frame)) return false;
  const frame = frameOf(project);
  return frame.every((v, i) => v === src.frame[i]) && sameErase(snapshot(shot.masks), src.boxes || []);
}

// The query of GET /api/projects/{pid}/mask-sticker for a picture or text mask cw x ch frame pixels; "" when it
// has nothing to show.
export function stickerQuery(m, cw, ch) {
  if (m.mode === "image" && !m.media) return "";
  if (m.mode === "text" && !String(m.text || "").trim()) return "";
  const q = m.mode === "image" ? { mode: "image", media: m.media }
    : { mode: "text", text: m.text, font: m.font || "", color: m.color || "#ffffff" };
  return new URLSearchParams({ ...q, w: cw, h: ch }).toString();
}
const BLUR = 0.04; // export.py MASK_BLUR
const BLOCK = 0.06; // export.py MASK_BLOCK

const even = (v) => Math.round(v / 2) * 2;

// Offset (dx, dy) of a tracked path (masktrack.py offset_at) at take time t: straight between its
// [t, dx, dy] points, held before the first and after the last.
export function trackOffset(track, t) {
  if (!track || !track.length) return [0, 0];
  if (t <= track[0][0]) return [track[0][1], track[0][2]];
  for (let i = 1; i < track.length; i++) {
    const [t1, x1, y1] = track[i];
    if (t <= t1) {
      const [t0, x0, y0] = track[i - 1];
      const k = t1 > t0 ? (t - t0) / (t1 - t0) : 1;
      return [x0 + (x1 - x0) * k, y0 + (y1 - y0) * k];
    }
  }
  const last = track[track.length - 1];
  return [last[1], last[2]];
}

const tracked = (masks) => masks.some((m) => m.track && m.track.length);

// The boxes where they stand at take time t: tracked ones moved along their path, kept inside the frame.
export function masksAt(masks, t) {
  if (!tracked(masks)) return masks;
  return masks.map((m) => {
    if (!m.track || !m.track.length) return m;
    const [dx, dy] = trackOffset(m.track, t);
    return { ...m, x: Math.min(Math.max(m.x + dx, 0), 1 - m.w), y: Math.min(Math.max(m.y + dy, 0), 1 - m.h) };
  });
}

// The crop export.py cuts for mask m, in frame pixels.
function maskBox(m, width, height) {
  const cw = Math.max(4, even(m.w * width));
  const ch = Math.max(4, even(m.h * height));
  return { cw, ch, cx: Math.min(even(m.x * width), width - cw), cy: Math.min(even(m.y * height), height - ch) };
}

// One pixel near the middle of every (2r + 1)-pixel block, spread over its block.
function pixelate(id, r) {
  const b = 2 * r + 1;
  return `<filter id="${id}" x="0" y="0" width="1" height="1" color-interpolation-filters="sRGB">`
    + `<feFlood x="${r}" y="${r}" width="1" height="1"/><feComposite width="${b}" height="${b}"/><feTile result="grid"/>`
    + `<feComposite in="SourceGraphic" in2="grid" operator="in"/><feMorphology operator="dilate" radius="${r}"/>`
    + `</filter>`;
}

// Markup of the boxes over a slot of `px` CSS pixels per frame pixel; nextId() names each mosaic's SVG filter,
// stickerUrl(query) is the address of a picture or text box's PNG.
export function maskMarkup(masks, width, height, px, nextId, stickerUrl = null) {
  let defs = "";
  const pct = (v, of) => `${((v / of) * 100).toFixed(3)}%`;
  const boxes = masks.map((m) => {
    const b = maskBox(m, width, height);
    const place = `left:${pct(b.cx, width)};top:${pct(b.cy, height)};width:${pct(b.cw, width)};height:${pct(b.ch, height)}`;
    if (m.mode === "erase") return `<div class="pl-mask pl-mask-erase" style="${place}"><span>待擦除</span></div>`;
    if (STICKER_MODES.includes(m.mode)) {
      const q = stickerUrl ? stickerQuery(m, b.cw, b.ch) : "";
      return q ? `<img class="pl-mask pl-mask-sticker" alt="" src="${stickerUrl(q).replace(/&/g, "&amp;")}" style="${place};opacity:${m.strength}">` : "";
    }
    let fx;
    if (m.mode === "mosaic") {
      const block = Math.max(2, Math.round(m.strength * height * BLOCK)) * px;
      const id = nextId();
      defs += pixelate(id, Math.max(1, Math.round((block - 1) / 2)));
      fx = `url(#${id})`;
    } else {
      const r = Math.max(1, Math.min(Math.round(m.strength * height * BLUR), Math.floor(Math.min(b.cw, b.ch) / 4)));
      fx = `blur(${(Math.sqrt((2 * r * r + 2 * r) / 3) * px).toFixed(2)}px)`; // spread of two box blur passes
    }
    return `<div class="pl-mask" style="${place};backdrop-filter:${fx}"></div>`;
  });
  return (defs ? `<svg class="pl-grade-defs" aria-hidden="true">${defs}</svg>` : "") + boxes.join("");
}
