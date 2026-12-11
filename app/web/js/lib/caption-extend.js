// 延長到下一句: a caption's new end is the start of the next caption on its row (the main 字幕 row, or its caption
// track), so the gap between the two lines closes, or an overlap goes. E does it for the selected caption
// (extendTarget), or for every caption selected together (extendManyTargets), the row header button does every caption on one row at once (extendAllTargets), and its neighbour only those that
// nearly meet the next one (joinCloseTargets). Shift+F1 and Shift+F3 trim the caption
// under the playhead and bring the neighbour on that side up to the cut (trimJoinTarget). Shift+↑ and Shift+↓ step the
// playhead through caption starts and ends (captionEdgeJump). Pure, so tests run it in node.
import { round } from "./format.js";

const EPS = 1e-3;
export const JOIN = 0.5; // 接上靠近的字幕: a gap or overlap shorter than this (seconds) closes, a longer pause stays
const MIN_LEN = 0.1; // the shortest caption a trim leaves, as F1 and F3 (vc/edits.py MIN_ITEM)
const num = (v) => Number(v || 0);

// The row each caption shows on: its caption track, or "main" (no track, or a track that no longer exists).
export function rowOf(project) {
  const tracks = new Set((project.captionTracks || []).map((t) => t.id));
  return (c) => (tracks.has(c.track) ? c.track : "main");
}

// The row of caption id, or "main" when there is no such caption.
export function captionRow(project, id) {
  const cap = (project.captions || []).find((c) => c.id === id);
  return cap ? rowOf(project)(cap) : "main";
}

export function extendTarget(project, id) {
  const caps = project.captions || [];
  const cap = caps.find((c) => c.id === id);
  if (!cap) return { error: "請先選取一則字幕" };
  const row = rowOf(project);
  const start = num(cap.start);
  const end = num(cap.end);
  const next = Math.min(Infinity, ...caps
    .filter((c) => c.id !== id && row(c) === row(cap) && num(c.start) > start + EPS)
    .map((c) => num(c.start)));
  if (next === Infinity) return { error: "這句後面沒有字幕可以對齊" };
  if (Math.abs(next - end) <= EPS) return { error: "這句已經接到下一句" };
  // Overlapping the next caption: the end comes back to where the next one starts (shortened is true).
  if (next < end) {
    if (next - start < MIN_LEN) return { error: "下一句幾乎和這句同時開始，縮短後這句會太短" };
    return { end: round(next, 3), shortened: true };
  }
  return { end: round(next, 3) };
}

// 裁剪並接上鄰句: F1 or F3 on the caption under the playhead t, then its neighbour on the row meets the cut, as one
// list of caption.update ops. side "start" trims the part before t and the previous caption ends at t; "end"
// trims the part after t and the next caption starts at t. The row is the selected caption's (id), else the main
// row. Returns {ops, joined} (joined false when no caption sits on that side), or {error}.
export function trimJoinTarget(project, id, t, side) {
  const caps = project.captions || [];
  const row = rowOf(project);
  const track = captionRow(project, id);
  const hits = caps.filter((c) => row(c) === track && num(c.start) < t && t < num(c.end));
  const cap = hits.find((c) => c.id === id) || hits[0];
  if (!cap) return { error: "播放頭下方沒有字幕" };
  const start = num(cap.start);
  if (t - start < MIN_LEN || num(cap.end) - t < MIN_LEN) return { error: "播放頭太靠近這句字幕的開頭或結尾" };
  const left = side === "start";
  const at = round(t, 3);
  const ops = [{ op: "caption.update", id: cap.id, patch: left ? { start: at } : { end: at } }];
  // The previous caption is the one that starts last before this one, the next the one that starts first after it.
  const dir = left ? -1 : 1;
  const near = caps.filter((c) => c.id !== cap.id && row(c) === track && dir * (num(c.start) - start) > EPS)
    .reduce((a, c) => (!a || dir * (num(c.start) - num(a.start)) < 0 ? c : a), null);
  if (!near) return { ops, joined: false };
  if (!left && num(near.end) - t < MIN_LEN) return { error: "下一句在播放頭之前就結束了，無法接到播放頭" };
  const field = left ? "end" : "start";
  if (Math.abs(num(near[field]) - t) > EPS) ops.push({ op: "caption.update", id: near.id, patch: { [field]: at } });
  return { ops, joined: true };
}

// Shift+↑ / Shift+↓: the playhead steps from t to the previous (dir -1) or next (dir 1) caption edge on a row (the
// selected caption's row, id, else the main row). Every start and end is a stop, so touching captions share one and a
// gap has two: going up from a caption's start lands on the end of the one before. Edges past max (the sequence end,
// where the playhead cannot go) are left out. Returns {t, id} (id is the caption starting at t, else the one ending
// there), or null when there is no edge that way.
export function captionEdgeJump(project, id, t, dir, max = Infinity) {
  const row = rowOf(project);
  const track = captionRow(project, id);
  const caps = (project.captions || []).filter((c) => row(c) === track);
  const edges = [...new Set(caps.flatMap((c) => [round(num(c.start), 3), round(num(c.end), 3)]))]
    .filter((e) => e <= max + EPS)
    .sort((a, b) => a - b);
  const at = dir > 0 ? edges.find((e) => e > t + EPS) : edges.reverse().find((e) => e < t - EPS);
  if (at == null) return null;
  const near = (v) => Math.abs(num(v) - at) <= EPS;
  const cap = caps.find((c) => near(c.start)) || caps.find((c) => near(c.end));
  return { t: at, id: cap.id };
}

// The captions among list that E would change, in start order, as [{id, end}] (shortened: true on one that
// overlapped the next). Captions already touching the next, and the last on their row, stay out.
function extendEach(project, list) {
  return [...list].sort((a, b) => num(a.start) - num(b.start))
    .flatMap((c) => {
      const to = extendTarget(project, c.id);
      if (to.error) return [];
      return [to.shortened ? { id: c.id, end: to.end, shortened: true } : { id: c.id, end: to.end }];
    });
}

// Every caption on row track ("main" or a caption track id) that E would change.
export function extendAllTargets(project, track) {
  const row = rowOf(project);
  return extendEach(project, (project.captions || []).filter((c) => row(c) === track));
}

// 接上靠近的字幕 (Shift+E, the row header button): the captions on row track that end less than JOIN before or after
// the next one starts, run on (or cut back) to it as E would. Longer pauses stay, so a gap left on purpose survives.
export function joinCloseTargets(project, track) {
  const ends = new Map((project.captions || []).map((c) => [c.id, num(c.end)]));
  return extendAllTargets(project, track).filter((x) => Math.abs(x.end - ends.get(x.id)) < JOIN);
}

// E with several captions selected together: each of ids runs on to the next caption on its row (only ends
// change, so every next start stays put). Returns [{id, end, shortened?}], empty when none needs it.
export function extendManyTargets(project, ids) {
  const want = new Set(ids);
  return extendEach(project, (project.captions || []).filter((c) => want.has(c.id)));
}
