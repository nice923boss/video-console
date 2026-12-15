// Flash frames (app/vc/flashframes.py): a picture that shows for only a few frames where the picture switches, such
// as a gap of a few frames between two upper-track clips that lets the shot below show through. The export check
// lists them; 逐一檢查 opens the bar over the edit view (components/flash-bar.js), which goes to each in turn and
// marks them on the timeline ruler. 略過 adds its key to project.flashIgnored (one undo step), for a jump cut meant so.
import { api } from "./api.js";
import { getState, setState } from "./store.js";
import { updateProject } from "./actions.js";
import { setTime } from "./clock.js";
import { revealTime, zoomToTime } from "../components/tl-view.js";

const pad = (n, w = 2) => String(Math.floor(n)).padStart(w, "0");
const ZOOM_PPS = 300; // px a second the timeline zooms in to when going to one, so a frame is about 10 px wide

// 210.1433 -> "03:30.14"
export function flashTime(t) {
  const s = Math.max(0, Number(t) || 0);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const cs = Math.floor((s % 60) * 100 + 1e-6);
  return `${h ? `${h}:` : ""}${pad(m)}:${pad(cs / 100)}.${pad(cs % 100)}`;
}

const sideName = (side) => {
  if (!side) return "";
  // The name goes in brackets: a shot named "18 第一章" would otherwise run into its number (#19 18 第一章).
  if (side.kind === "overlay") return `「${side.layer || "上層"}」軌片段${side.label ? `（${side.label}）` : ""}`;
  if (side.kind === "black") return "黑畫面";
  return `主畫面 #${side.shot}${side.label ? `（${side.label}）` : ""}`;
};

// What the viewer sees at the flash, in a sentence.
export function flashText(f) {
  const n = `${f.frames} 幀`;
  const nextToUpper = (f.before && f.before.kind === "overlay") || (f.after && f.after.kind === "overlay");
  if (f.kind === "black") return `閃出 ${n}黑畫面（主畫面已隱藏或停用）${nextToUpper ? "，上層片段沒接上" : ""}`;
  if (f.kind === "shot" && nextToUpper) return `上層片段沒接上，露出${sideName(f)} ${n}`;
  return `${sideName(f)}只出現 ${n}`;
}

export const flashTitle = (f) => `前：${sideName(f.before) || "影片開頭"}\n後：${sideName(f.after) || "影片結尾"}`;

export async function fetchFlashes(pid) {
  const res = await api.get(`/api/projects/${encodeURIComponent(pid)}/flash-frames`);
  return (res && res.flashes) || [];
}

// Moves the playhead to the flash's first frame and zooms the timeline in around it.
export function goToFlash(f) {
  setTime(f.start);
  zoomToTime(f.start, ZOOM_PPS);
  revealTime(f.start);
}

export function skipFlash(key) {
  const { project } = getState();
  const keys = (project && project.flashIgnored) || [];
  if (keys.includes(key)) return Promise.resolve(null);
  return updateProject({ flashIgnored: [...keys, key] }, { label: "略過閃幀提醒" });
}

export function unskipAllFlashes() {
  return updateProject({ flashIgnored: [] }, { label: "恢復所有閃幀提醒" });
}

// Opens the bar over the edit view at the flash with this key (the first one when absent).
export function startFlashReview(key = null) {
  const { pid, flashReview } = getState();
  setState({ view: "edit", flashReview: { pid, key, n: ((flashReview && flashReview.n) || 0) + 1 } });
}
