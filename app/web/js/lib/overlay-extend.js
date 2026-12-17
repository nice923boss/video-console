// E on an upper-track picture (an image or a freeze-frame still, media kind "image"): its end runs on to where
// the next clip on its track starts, or with none after it, to the end of the video (`end`, the picture lane's
// length, which is the export length). A clip that runs past the video end with nothing after it comes back to the
// end. Video clips stay: their length is bound by the file. Pure, so tests run it in node.
import { round } from "./format.js";

const EPS = 1e-3;
const MIN_STILL = 0.2; // the shortest still, as vc/edits.py MIN_STILL
const num = (v) => Number(v || 0);

export const isStillOverlay = (project, item) => ((project.media || {})[item.mediaId] || {}).kind === "image";

// {length, to: "next" | "end", shortened?} for overlay id, or {error}.
export function overlayExtendTarget(project, id, end) {
  const list = project.overlays || [];
  const item = list.find((o) => o.id === id);
  if (!item) return { error: "先選取上方軌的圖片或靜幀片段" };
  if (!isStillOverlay(project, item)) return { error: "影片片段的長度受原檔限制，E 只延長圖片與靜幀片段" };
  const start = num(item.start);
  const stop = start + num(item.length);
  const next = Math.min(Infinity, ...list
    .filter((o) => o.id !== id && o.layer === item.layer && num(o.start) > start + EPS)
    .map((o) => num(o.start)));
  // A next clip past the video end does not count: the picture stops at the end anyway.
  const to = next <= end + EPS ? "next" : "end";
  const target = to === "next" ? next : end;
  if (to === "end" && end <= EPS) return { error: "畫面軌沒有鏡頭，找不到影片結尾" };
  if (target - start < MIN_STILL) return { error: to === "end" ? "這段在影片結尾之後，無法對齊" : "下一段幾乎和這段同時開始" };
  // Already there: `to` stays, so the panel button can still name where the end sits.
  if (Math.abs(target - stop) <= EPS) return { error: to === "next" ? "這段已經接到下一段" : "這段已經到影片結尾", to };
  const length = round(target - start, 3);
  return target < stop ? { length, to, shortened: true } : { length, to };
}

// Every one of `ids` that can run on, each against the clips as they are now (clips on a track never overlap,
// so each stops at its own neighbour): [{id, length, to, shortened?}].
export function overlayExtendMany(project, ids, end) {
  return ids.map((id) => ({ id, ...overlayExtendTarget(project, id, end) })).filter((x) => !x.error);
}
