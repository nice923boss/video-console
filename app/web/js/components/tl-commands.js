// Timeline commands on keys (lib/keymap.js "edit.*") beyond the playhead edits in tl-edit.js: enable or
// disable, volume, the I/O range, markers, freeze frames, detached sound, reverse, speed and keyframes.
// Each acts on the selected item, or with nothing selected on the picture clip under the playhead. The
// server works out the volume, freeze, detach, reverse and keyframe edits (POST /edit, vc/edits.py), the same
// ones Claude's edits get; it also refuses what cannot be done there (an image has no sound...).
import { ops, editCmd, focusShot, updateShot, LINK_PREF } from "../lib/actions.js";
import { showEditCat } from "../lib/edit-panes.js";
import { getState, setState } from "../lib/store.js";
import { clock, setTime, setPlaying, onClock } from "../lib/clock.js";
import { newId, round, clamp, fmtTime } from "../lib/format.js";
import { clipIndexAt, clipSpeed, audioLength, audioMedia, videoTake, sequenceDuration } from "../lib/sequence.js";
import { overlayExtendTarget, overlayExtendMany } from "../lib/overlay-extend.js";
import { slipRange } from "../lib/roll.js";
import { showQueued, submitJob, upsertJobs } from "../lib/jobs-actions.js";
import { keyHint, undoKeyText } from "../lib/keymap.js";
import { readPref } from "../lib/prefs.js";
import {
  extendTarget, extendAllTargets, extendManyTargets, joinCloseTargets, JOIN, captionRow, trimJoinTarget, captionEdgeJump,
} from "../lib/caption-extend.js";
import { mergeSelTarget } from "../lib/caption-split.js";
import { toast } from "./toast.js";
import { confirmDialog } from "./overlay.js";
import { multiAudio } from "./tl-audio-sel.js";
import { multiClip, CLIP_SEL_TYPES } from "./tl-clip-sel.js";
import { multiMix, inMix, mixOf, KINDS } from "./tl-mix-sel.js";

const LISTS = { audio: "audio", overlay: "overlays", caption: "captions", adjust: "adjustments" };
export const OFF_FIELD = { shot: "disabled", overlay: "disabled", caption: "disabled", audio: "muted", adjust: "hidden" };
export const KEYABLE = ["overlay", "audio", "adjust"];

export const MARKER_COLORS = [
  { value: "blue", label: "藍色", hex: "#6ea8ff" }, { value: "red", label: "紅色", hex: "#ff6b6b" },
  { value: "orange", label: "橘色", hex: "#f5b14c" }, { value: "yellow", label: "黃色", hex: "#f2d94e" },
  { value: "green", label: "綠色", hex: "#4fd18b" }, { value: "purple", label: "紫色", hex: "#b28cff" },
];

const warn = (text) => toast(text, { level: "warn" });

// What a command acts on: {type, item, start, length, clip}, or null.
export function current(project, clips, sel) {
  if (sel && sel.type !== "shot") {
    const item = (project[LISTS[sel.type]] || []).find((x) => x.id === sel.id);
    if (!item) return null;
    const start = Number(item.start || 0);
    const length = sel.type === "audio" ? audioLength(item, audioMedia(project, item))
      : sel.type === "caption" ? Number(item.end || 0) - start : Number(item.length || 0);
    return { type: sel.type, item, start, length, clip: null };
  }
  const clip = sel ? clips.find((c) => c.shot.id === sel.id) : clips[clipIndexAt(clips, clock.time)];
  if (clip) return { type: "shot", item: clip.shot, start: clip.start, length: clip.length, clip };
  const shot = sel && project.shots.find((s) => s.id === sel.id);
  return shot ? { type: "shot", item: shot, start: 0, length: 0, clip: null } : null;
}

// Picture commands (reverse, speed) use the selected shot, else the shot under the playhead.
const currentShot = (project, clips, sel) => current(project, clips, sel && sel.type === "shot" ? sel : null);

// The items selected together with `sel` (shots, audio clips, upper-track clips, captions or adjustment layers),
// else just `item`. In a selection of several kinds, those of its own kind.
export function together(project, sel, item) {
  const s = getState();
  const mix = multiMix(s);
  if (mix && sel && inMix(mix, sel.type, sel.id)) return mixOf(project, mix, sel.type);
  if (sel && sel.type === "shot" && s.selected.length > 1 && s.selected.includes(sel.id)) {
    return project.shots.filter((x) => s.selected.includes(x.id));
  }
  const audio = sel && sel.type === "audio" && multiAudio(s);
  if (audio && audio.includes(sel.id)) return (project.audio || []).filter((a) => audio.includes(a.id));
  const many = sel && CLIP_SEL_TYPES.includes(sel.type) && multiClip(s);
  if (many && many.includes(sel.id)) return (project[LISTS[sel.type]] || []).filter((x) => many.includes(x.id));
  return [item];
}

// Every clip selected together with `sel`, whatever its kind, as [{type, item}].
export function selectedWith(project, sel) {
  const mix = multiMix(getState());
  if (mix && inMix(mix, sel.type, sel.id)) {
    return Object.keys(KINDS).flatMap((type) => mixOf(project, mix, type).map((item) => ({ type, item })));
  }
  const item = (project[KINDS[sel.type].list] || []).find((x) => x.id === sel.id);
  return item ? together(project, sel, item).map((x) => ({ type: sel.type, item: x })) : [];
}

// With several clips selected, one press turns them all off when any is on, else all back on; one undo step.
export function toggleEnabled(project, clips, sel) {
  const cur = current(project, clips, sel);
  if (!cur) return warn("播放頭下方沒有片段");
  const items = sel ? selectedWith(project, sel) : [{ type: cur.type, item: cur.item }];
  const off = items.some(({ type, item }) => !item[OFF_FIELD[type]]);
  const what = items.length > 1 ? ` ${items.length} 個片段` : "片段";
  ops(items.map(({ type, item }) => ({ op: `${type}.update`, id: item.id, patch: { [OFF_FIELD[type]]: off } })),
    { label: `${off ? "停用" : "啟用"}${what}` });
}

// The "滿版" switch of upper-track clips: on fits each whole picture to the frame (keeping its own place, size,
// crop and rotation for when it goes off). Several picked together all go on when any is off, else all off.
export function toggleFull(project, clips, sel) {
  const cur = current(project, clips, sel);
  if (!cur || cur.type !== "overlay") return warn("先選取上方軌的片段");
  const items = together(project, sel, cur.item);
  const on = items.some((x) => !x.full);
  const what = items.length > 1 ? `（${items.length} 個）` : "";
  ops(items.map((x) => ({ op: "overlay.update", id: x.id, patch: { full: on } })), { label: `${on ? "開啟" : "關閉"}滿版${what}` });
}

// The selected caption runs on to where the next caption on its row starts; one that overlaps it is cut back there.
// With several captions selected together, each of them does, as one undo step. On an upper-track picture or still
// the key does extendOverlay.
export async function extendCaption(project, clips, sel) {
  if (sel && sel.type === "overlay") return extendOverlay(project, clips, sel);
  if (sel && sel.type === "shot") return warn("畫面軌的鏡頭前後相接，E 延長的是字幕和上方軌的圖片、靜幀片段");
  if (!sel || sel.type !== "caption") return warn("先選取字幕，或上方軌的圖片、靜幀片段");
  const many = multiClip(getState());
  if (many && many.includes(sel.id)) return extendMany(project, many);
  const to = extendTarget(project, sel && sel.type === "caption" ? sel.id : null);
  if (to.error) return warn(to.error);
  const res = await ops([{ op: "caption.update", id: sel.id, patch: { end: to.end } }],
    { label: to.shortened ? "字幕結尾縮到下一句" : "延長字幕到下一句" });
  if (res && to.shortened) toast("這句和下一句重疊，已把結尾縮到下一句的開頭", { id: "tl-extend" });
}

async function extendMany(project, ids) {
  const list = extendManyTargets(project, ids);
  if (!list.length) return warn("選取的字幕都已經接到下一句，或後面沒有字幕");
  const res = await ops(list.map(({ id, end }) => ({ op: "caption.update", id, patch: { end } })),
    { label: `選取的字幕接到下一句（${list.length} 句）` });
  const cut = list.filter((x) => x.shortened).length;
  const what = [list.length - cut && `延長 ${list.length - cut} 句`, cut && `縮短 ${cut} 句重疊的`].filter(Boolean).join("、");
  const skip = ids.length - list.length;
  if (res) toast(`已把選取的字幕接到下一句的開頭（${what}${skip ? `，${skip} 句不用改` : ""}），${undoKeyText()}一次還原`, { level: "success" });
}

// E on an upper-track image or still: it runs on to the next clip on its track, else to the end of the video
// (lib/overlay-extend.js). With several clips selected together, each still does, as one undo step.
async function extendOverlay(project, clips, sel) {
  const end = sequenceDuration(clips);
  const many = multiClip(getState());
  if (many && many.includes(sel.id) && many.length > 1) {
    const list = overlayExtendMany(project, many, end);
    if (!list.length) return warn("選取的片段都已經接到下一段或影片結尾，或是影片片段");
    const res = await ops(list.map(({ id, length }) => ({ op: "overlay.update", id, patch: { length } })),
      { label: `延長選取的圖片（${list.length} 段）` });
    const skip = many.length - list.length;
    if (res) toast(`已延長 ${list.length} 段${skip ? `，${skip} 段不用改或是影片片段` : ""}，${undoKeyText()}一次還原`, { level: "success" });
    return;
  }
  const to = overlayExtendTarget(project, sel.id, end);
  if (to.error) return warn(to.error);
  const where = to.to === "next" ? "下一段" : "影片結尾";
  const res = await ops([{ op: "overlay.update", id: sel.id, patch: { length: to.length } }],
    { label: to.shortened ? `圖片結尾縮到${where}` : `延長圖片到${where}` });
  if (res && to.shortened) toast("這段超過影片結尾，已把結尾縮到影片結尾", { id: "tl-extend" });
}

// Every caption on one row ends where the next one starts (gaps close, overlaps are cut back), as one undo step: the row header button
// (components/tl-captions.js) names the row; the key takes the selected caption's row, else the main 字幕 row.
export async function extendRow(project, track) {
  const list = extendAllTargets(project, track);
  if (!list.length) return warn("這一列的字幕之間沒有空檔或重疊要處理");
  const res = await ops(list.map(({ id, end }) => ({ op: "caption.update", id, patch: { end } })),
    { label: `整列字幕接到下一句（${list.length} 句）` });
  const cut = list.filter((x) => x.shortened).length;
  const what = [list.length - cut && `延長 ${list.length - cut} 句`, cut && `縮短 ${cut} 句重疊的`].filter(Boolean).join("、");
  if (res) toast(`已把字幕結尾接到下一句的開頭（${what}），${undoKeyText()}一次還原`, { level: "success" });
}

export const extendSelRow = (project, clips, sel) =>
  extendRow(project, captionRow(project, sel && sel.type === "caption" ? sel.id : null));

// 接上靠近的字幕: on one row, each caption ending less than JOIN from where the next one starts runs on (or is cut back)
// to it, as one undo step; longer pauses stay. The row header button names the row; Shift+E takes the selected
// caption's row, else the main 字幕 row.
export async function joinCloseRow(project, track) {
  const list = joinCloseTargets(project, track);
  if (!list.length) return warn(`這一列沒有相距不到 ${JOIN} 秒的字幕要接上`);
  const res = await ops(list.map(({ id, end }) => ({ op: "caption.update", id, patch: { end } })),
    { label: `接上靠近的字幕（${list.length} 句）` });
  const cut = list.filter((x) => x.shortened).length;
  const what = [list.length - cut && `延長 ${list.length - cut} 句`, cut && `縮短 ${cut} 句重疊的`].filter(Boolean).join("、");
  if (res) toast(`已接上相距不到 ${JOIN} 秒的字幕（${what}），${undoKeyText()}一次還原`, { level: "success" });
}

export const joinCloseSelRow = (project, clips, sel) =>
  joinCloseRow(project, captionRow(project, sel && sel.type === "caption" ? sel.id : null));

// 合併到上一句 (Ctrl+Enter) on the caption selected on the timeline, as the key does in its text box; the merged line stays selected.
export async function mergeCaption(project, clips, sel) {
  const got = mergeSelTarget(project, sel);
  if (got.error) return warn(got.error);
  const res = await ops(got.ops, { label: "合併到上一句" });
  if (res) setState({ editSel: { type: "caption", id: got.id } });
}

// Shift+F1 / Shift+F3: trim the caption under the playhead like F1 / F3, and the caption before (or after) it on
// the row meets the cut like E, as one undo step.
export async function trimJoinCaption(project, clips, sel, side) {
  const got = trimJoinTarget(project, sel && sel.type === "caption" ? sel.id : null, clock.time, side);
  if (got.error) return warn(got.error);
  const left = side === "start";
  const res = await ops(got.ops, { label: `${left ? "向左" : "向右"}裁剪字幕${got.joined ? `並接上${left ? "前" : "後"}一句` : ""}` });
  if (res && !got.joined) toast(`${left ? "前面" : "後面"}沒有字幕可以接上，只裁剪了這句`, { id: "tl-trim-join" });
}

// ---------------------------------------------------------------- volume
const fmtDb = (v) => (v <= 0.0011 ? "靜音" : `${(20 * Math.log10(v)).toFixed(1)} dB`);

// dir +1 / -1 dB. With an I/O range that covers only part of the clip, the range gets louder or softer
// through volume keyframes (ramping in and out at each end); otherwise the whole clip does.
export function nudgeVolume(project, clips, sel, dir, range) {
  const cur = current(project, clips, sel);
  if (!cur) return warn("先選取音訊或上方畫面的片段");
  const span = range ? { in: range.in, out: range.out } : {};
  // Quick presses on the same span are one undo step. A whole-clip press can set the volume while a ranged one
  // sets keyframes, and a merged step only puts back what its first press changed, so each span keys its own.
  const scope = range ? `${range.in}-${range.out}` : "all";
  editCmd({ cmd: "volume", type: cur.type, id: cur.item.id, db: dir, ...span, t: clock.time },
    { coalesce: `${cur.item.id}:nudge-volume:${scope}` }).then((res) => {
    if (res) toast(`${res.partial ? "區域內音量" : "音量"} ${fmtDb(res.level)}`, { id: "tl-volume", duration: 1500 });
  });
}

// S after an R range (tl-range.js): the sound of the selected clips (and those picked with them) inside the range
// goes silent through four volume keys (vc/mute.py); with nothing selected, the picture clips' own sound under it.
export async function muteRange(project, clips, sel, range) {
  if (!range) return warn("先按 R 在軌道上拖曳選出區域（或用 I／O 設定入出點）");
  const cur = sel ? current(project, clips, sel) : null;
  if (sel && !cur) return warn("先選取要靜音的片段");
  const type = cur ? cur.type : "shot";
  const items = cur ? together(project, sel, cur.item) : clips.map((c) => c.shot);
  const ids = inRange(project, clips, type, items, range);
  if (!ids.length) return warn(cur ? "區域沒有蓋到選取的片段" : "區域裡沒有鏡頭");
  const res = await editCmd({ cmd: "mute", type, ids, in: range.in, out: range.out });
  if (!res) return;
  setState({ editRange: null }); // one-shot: the range is used up, the next mute starts from a new R drag
  toast(`已把區域靜音${res.count > 1 ? `（${res.count} 個片段）` : ""}，${undoKeyText()}一次還原`, { level: "success" });
}

// The ids of the items of one type that overlap the range.
function inRange(project, clips, type, items, range) {
  const where = (x) => {
    if (type !== "shot") return [Number(x.start || 0), type === "audio" ? audioLength(x, audioMedia(project, x)) : Number(x.length || 0)];
    const c = clips.find((k) => k.shot.id === x.id);
    return c ? [c.start, c.length] : [0, 0];
  };
  return items.filter((x) => {
    const [a, len] = where(x);
    return Math.min(range.out, a + len) - Math.max(range.in, a) > 0.01;
  }).map((x) => x.id);
}

// Backspace or Delete after an R range (vc/rangecut.py). "clips": the selected clips (and those picked with them)
// are cut at both ends and the part inside deleted, leaving a gap; a shot's own sound is silenced there instead,
// and with nothing selected that applies to the shots under the range. "picture": every track is cut at both ends,
// as Shift+Alt+B at each, and the shots inside are deleted. Returns false when there is no range, or the selection
// lies outside it (a range left over from earlier), so the key does its plain delete.
export function cutRange(project, clips, sel, range, mode) {
  if (!range) return false;
  const cur = sel ? current(project, clips, sel) : null;
  if (sel && !cur) return false;
  const type = cur ? cur.type : "shot";
  const ids = inRange(project, clips, type, cur ? together(project, sel, cur.item) : clips.map((c) => c.shot), range);
  if (cur && !ids.length) return false;
  if (mode === "clips" && !ids.length) {
    warn("區域裡沒有鏡頭");
    return true;
  }
  runCutRange(mode, type, ids, range);
  return true;
}

async function runCutRange(mode, type, ids, range) {
  if (mode === "picture" && (getState().settings.ui || {}).confirmDelete !== false) {
    const ok = await confirmDialog({
      title: `剪掉 ${fmtTime(range.in)} 到 ${fmtTime(range.out)} 的畫面？`,
      message: `所有軌道在區域入點與出點分割，再刪掉區域內的鏡頭；${readPref(LINK_PREF, true, (v) => typeof v === "boolean")
        ? "鏡頭上方的字幕、音訊、上層畫面與標記跟著刪除，後面往前補，" : ""}${undoKeyText()}可以一次復原。`,
      confirmLabel: "剪掉",
      danger: true,
    });
    if (!ok) return;
  }
  const data = mode === "picture" ? { cmd: "cutRange", mode, in: range.in, out: range.out }
    : { cmd: "cutRange", mode, type, ids, in: range.in, out: range.out };
  const res = await editCmd(data);
  if (!res) return;
  setState({ editRange: null, editSel: null });
  if (mode === "picture") setTime(range.in);
  const what = mode === "picture" ? `已剪掉區域畫面（${res.count} 個鏡頭）`
    : type === "shot" ? "已把區域內的原聲切開並靜音" : `已刪除區域內的片段${res.count > 1 ? `（${res.count} 個）` : ""}`;
  toast(`${what}，${undoKeyText()}一次還原`, { level: "success" });
}

// ---------------------------------------------------------------- I/O range
export function markIn(end) {
  const t = round(clock.time, 3);
  const old = getState().editRange;
  setState({ editRange: { in: t, out: old && old.out > t + 0.01 ? old.out : round(Math.max(end, t + 1), 3) } });
}

export function markOut() {
  const t = round(clock.time, 3);
  if (t < 0.01) return warn("出點要在入點後面");
  const old = getState().editRange;
  setState({ editRange: { in: old && old.in < t - 0.01 ? old.in : 0, out: t } });
}

export function rangeFromClip(project, clips, sel) {
  const cur = current(project, clips, sel);
  if (!cur || !(cur.length > 0)) return warn("先選取片段，或把播放頭移到片段上");
  setState({ editRange: { in: round(cur.start, 3), out: round(cur.start + cur.length, 3) } });
}

export const clearRange = () => setState({ editRange: null });

let stopRange = null;

// Plays from the in point and stops at the out point, or with the player's loop on (player.js
// "vc.player.loop") goes back to the in point; pausing or playing backwards drops the stop.
export function playRange() {
  const r = getState().editRange;
  if (!r) return warn(`先設定區域的入點${keyHint("edit.markIn")}與出點${keyHint("edit.markOut")}`);
  if (stopRange) stopRange();
  setPlaying(false);
  setTime(r.in);
  setPlaying(true);
  const off = onClock((c) => {
    if (c.playing && c.rate > 0 && c.time < r.out) return;
    if (c.playing && c.rate > 0 && readPref("vc.player.loop", false, (v) => typeof v === "boolean")) {
      setTime(r.in);
      return;
    }
    off();
    stopRange = null;
    if (c.playing && c.rate > 0) {
      setPlaying(false);
      setTime(r.out);
    }
  });
  stopRange = off;
}

// ---------------------------------------------------------------- markers
const markerAt = (project, t) => (project.markers || []).find((m) => Math.abs(Number(m.start) - t) < 0.05);

export function markerAdd(project) {
  const t = round(clock.time, 3);
  if (markerAt(project, t)) return warn("播放頭這裡已經有標記");
  ops([{ op: "marker.add", item: { id: newId("mk"), start: t, color: "blue", name: "" } }], { label: "新增標記" });
}

export function markerColor(project) {
  const m = markerAt(project, clock.time);
  if (!m) return warn(`播放頭這裡沒有標記，先按${keyHint("edit.markerAdd")}新增`);
  const i = MARKER_COLORS.findIndex((c) => c.value === m.color);
  const next = MARKER_COLORS[(i + 1) % MARKER_COLORS.length];
  ops([{ op: "marker.update", id: m.id, patch: { color: next.value } }], { label: "修改標記顏色" });
  toast(`標記改成${next.label}`, { id: "tl-marker", duration: 1500 });
}

// Moves the playhead to the next (dir 1) or previous marker; returns its time, or null when there is none.
export function markerJump(project, dir) {
  const starts = (project.markers || []).map((m) => Number(m.start)).sort((x, y) => x - y);
  const t = clock.time;
  const hit = dir > 0 ? starts.find((s) => s > t + 0.01) : [...starts].reverse().find((s) => s < t - 0.01);
  if (hit == null) {
    toast(dir > 0 ? "後面沒有標記" : "前面沒有標記", { id: "tl-marker", duration: 1500 });
    return null;
  }
  setTime(hit);
  return hit;
}

// Shift+↑ / Shift+↓: the playhead moves to the previous (dir -1) or next caption start or end on the selected caption's
// row (else the main row) and that caption is selected, outside watch mode. Returns the time, or null when there is none.
export function captionJump(project, sel, dir) {
  const id = sel && sel.type === "caption" ? sel.id : null;
  const hit = captionEdgeJump(project, id, clock.time, dir, clock.duration);
  if (!hit) {
    toast(dir > 0 ? "後面沒有字幕" : "前面沒有字幕", { id: "tl-caption-jump", duration: 1500 });
    return null;
  }
  setTime(hit.t);
  if (!getState().watch) setState({ editSel: { type: "caption", id: hit.id } });
  return hit.t;
}

// ---------------------------------------------------------------- picture
// Splits the video clip under the playhead there and puts a still of that frame in between (before or
// after the clip when the playhead is at an edge). The still is filled in by a lastframe job. A selected
// upper-track clip gets its still on its own track instead, once the job has grabbed the picture.
export function freezeFrame(project, clips, sel) {
  const t = round(clock.time, 3);
  const over = sel && sel.type === "overlay" ? current(project, clips, sel) : null;
  if (over && (t < over.start - 1e-3 || t > over.start + over.length + 1e-3)) return warn("播放頭不在選取的片段上");
  editCmd({ cmd: "freeze", t, ...(over && { type: "overlay", id: over.item.id }) })
    .then((res) => res && res.job && showQueued(res.job));
}

// Detach: the shot's sound becomes an audio clip under it and the shot itself plays silent. Again on the
// shot or that audio: the audio clips go and the shot plays its own sound again (with the shots cut from
// the same footage).
export function detachAudio(project, clips, sel) {
  const cur = current(project, clips, sel);
  const detached = cur && (cur.type === "audio" ? cur.item.shotId : cur.type === "shot" && cur.item.audioDetached);
  if (detached) {
    editCmd({ cmd: "restore", id: cur.item.id });
    return;
  }
  const clip = cur && cur.type === "shot" ? cur.clip : null;
  if (!clip) return warn("先選取畫面軌上的鏡頭，或把播放頭移到鏡頭上");
  editCmd({ cmd: "detach", id: clip.shot.id }).then((res) => {
    if (res && res.id) setState({ editSel: { type: "audio", id: res.id } });
  });
}

export const isReverse = (take) => !!(take && take.source && take.source.tool === "reverse");

// A reversed copy is rendered once (a "reverse" job); after that the key switches between the two.
export function reverseClip(project, clips, sel) {
  const cur = currentShot(project, clips, sel);
  if (!cur || cur.type !== "shot") return warn("倒放只能用在影片鏡頭");
  editCmd({ cmd: "reverse", id: cur.item.id }).then((res) => res && res.job && showQueued(res.job));
}

export const isStabilized = (take) => !!(take && take.source && take.source.tool === "stabilize");

// A stabilized copy of the clip's range is rendered once (a "stabilize" job); after that the box switches between
// the two, until the clip is trimmed wider than the copy. type "overlay": an upper-track clip (its copy is a library item).
// settings (stab-panel.js STAB_DEFAULTS keys): make sure it is stabilized exactly that way, rendering anew if needed.
export function stabilizeClip(id, type = "shot", settings = null) {
  const extra = settings ? { on: true, settings } : {};
  editCmd({ cmd: "stabilize", id, type, ...extra }).then((res) => res && res.job && showQueued(res.job));
}

// Several shots in one undo step (the multi-select inspector): on stabilizes the video shots not yet stabilized,
// off switches the stabilized ones back; copies not made yet render in the background.
export function stabilizeShots(ids, on) {
  editCmd({ cmd: "stabilizeShots", ids, on }).then((res) => {
    if (!res) return;
    const jobs = res.jobs || [];
    upsertJobs(jobs);
    toast(jobs.length ? `${res.label}，${jobs.length} 個在背景處理` : res.label, { duration: 2400 });
  });
}

// A stabilize job queued or running for a shot id, or for an upper-track clip id (payload.overlay).
function stabRendering(id) {
  const { pid, jobs } = getState();
  return (jobs || []).some((j) => j.pid === pid && j.kind === "stabilize" && (j.status === "queued" || j.status === "running")
    && (j.shotId === id || (j.payload && j.payload.overlay === id)));
}

// The 防抖 keys: on (edit.stabilize) only turns stabilizing on, off (edit.unstabilize) only back off, so a second
// press never undoes the first; it says the clips already are. They act on the selected video shots or upper-track
// video clips, else the shot under the playhead.
export function stabilizeSet(project, clips, sel, on) {
  const over = sel && sel.type === "overlay";
  const cur = over ? current(project, clips, sel) : currentShot(project, clips, sel);
  if (!cur || (!over && cur.type !== "shot")) return warn("先選取影片鏡頭，或把播放頭移到鏡頭上");
  const sourceOf = over ? (o) => project.media[o.mediaId] : (s) => videoTake(project, s);
  const items = together(project, over || (sel && sel.type === "shot") ? sel : null, cur.item);
  const videos = items.filter((x) => { const src = sourceOf(x); return src && src.kind === "video"; });
  const what = over ? "片段" : "鏡頭";
  if (!videos.length) return warn(`防抖只能用在影片${what}`);
  const todo = videos.filter((x) => isStabilized(sourceOf(x)) !== on && !stabRendering(x.id));
  if (!todo.length) {
    const busy = videos.some((x) => stabRendering(x.id));
    const state = on ? "已經防抖" : "沒有防抖";
    return toast(busy ? "防抖處理中，請稍候" : videos.length > 1 ? `選取的影片${what}都${state}` : `這個${what}${state}`,
      { id: "stabilize", duration: 2000 });
  }
  if (!over && todo.length > 1) return stabilizeShots(todo.map((x) => x.id), on);
  for (const x of todo) {
    editCmd({ cmd: "stabilize", id: x.id, type: over ? "overlay" : "shot", on }).then((res) => {
      if (!res) return;
      if (res.job) showQueued(res.job);
      else toast(res.label, { id: "stabilize", duration: 2000 });
    });
  }
}

// Opens the speed setting in the inspector: a shot's (SpeedSection in insp-edit.js), a selected audio clip's or
// upper-track video clip's (AudioPanel / OverlayPanel in edit-props.js), or the one speed of a set of them picked together.
// The "隱藏分鏡畫面" key: the selected shot, else the shot under the playhead, shows black while its sound
// plays (for a full-frame upper-track clip over it), or shows its picture again.
export function togglePictureHidden(project, clips, sel) {
  const cur = currentShot(project, clips, sel);
  if (!cur || cur.type !== "shot") return warn("先選取鏡頭，或把播放頭移到鏡頭上");
  const hidden = !!cur.item.pictureHidden;
  updateShot(cur.item.id, { pictureHidden: !hidden }, { label: hidden ? "顯示分鏡畫面" : "隱藏分鏡畫面" });
}

// The "語音轉字幕" key: the selected shot, else the shot under the playhead, like the shot inspector's button.
export function transcribeShot(project, clips, sel) {
  const cur = currentShot(project, clips, sel);
  if (!cur || cur.type !== "shot") return warn("先選取鏡頭，或把播放頭移到鏡頭上");
  if (!cur.clip) return warn("這個鏡頭不在序列裡，放回序列後才能轉成字幕");
  const vid = videoTake(project, cur.item);
  if (!vid || !vid.hasAudio) return warn("這個鏡頭沒有原聲可以轉成字幕");
  const { pid, jobs } = getState();
  const busy = (jobs || []).some((j) => j.pid === pid && j.kind === "transcribe" && j.shotId === cur.item.id
    && (j.status === "queued" || j.status === "running"));
  if (busy) return toast("這個鏡頭正在轉成字幕，請稍候", { id: "transcribe", duration: 2000 });
  submitJob("transcribe", cur.item.id);
}

export function focusSpeed(project, clips, sel) {
  if (sel && sel.type === "audio") {
    if (!(project.audio || []).some((a) => a.id === sel.id)) return;
    setState({ editSel: { type: "audio", id: sel.id }, audioSel: null });
  } else if (sel && sel.type === "overlay") {
    const cur = current(project, clips, sel);
    if (!cur) return;
    const many = multiClip(getState());
    const set = many && many.includes(cur.item.id) ? (project.overlays || []).filter((o) => many.includes(o.id)) : [cur.item];
    if (!set.some((o) => (project.media[o.mediaId] || {}).kind === "video")) return warn("變速只能用在影片片段（圖片沒有速度）");
    const pick = { type: "overlay", id: cur.item.id };
    setState(set.length > 1 ? { editSel: pick } : { editSel: pick, clipSel: null });
  } else {
    const cur = currentShot(project, clips, sel);
    if (!cur || cur.type !== "shot" || !videoTake(project, cur.item)) return warn("變速只能用在影片鏡頭");
    setState({ editSel: { type: "shot", id: cur.item.id } });
    showEditCat("time");
    focusShot(cur.item.id, { tab: "edit" });
  }
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const el = document.querySelector(".insp-speed select, .insp-speed input");
    if (el) el.focus();
  }));
}

// ---------------------------------------------------------------- slip by frames
// Ctrl+Alt+Left/Right (with Shift, ten frames): the clip keeps its place and length while its in and out points
// move `frames` frames of its footage earlier or later (dir -1 or 1), stopping at the footage's ends. A shot goes through the trim tool's slip (POST /edit "slip", its own
// sound follows the picture); an upper-track video clip moves its `in`. Presses in a row
// make one undo step. The project here can lag the presses already sent, so an upper-track clip counts on from
// the last `in` it was given.
let slipping = null;
const frameRate = (project, fps) => (Number(fps) > 0 ? Number(fps) : Math.max(1, Number(project.settings.fps) || 24));
// The frame start `n` frames from `t` in direction `dir`: counted from `t` when it sits on a frame start (within
// a twentieth of a frame, since in points keep 3 decimals), else from the nearest frame start that way.
const stepFrame = (t, fps, dir, n = 1) =>
  (dir > 0 ? Math.floor(t * fps + 0.05) + n : Math.ceil(t * fps - 0.05) - n) / fps;

export function slipFrame(project, clips, sel, dir, frames = 1) {
  const cur = sel && sel.type === "overlay" ? current(project, clips, sel) : currentShot(project, clips, sel);
  if (!cur || (cur.type !== "shot" && cur.type !== "overlay")) return warn("滑動內容只能用在影片鏡頭或上方軌的影片片段");
  const edge = dir > 0 ? "已經是素材最後面的畫面" : "已經是素材最前面的畫面";
  if (cur.type === "overlay") {
    const item = cur.item;
    const media = project.media[item.mediaId] || {};
    if (media.kind !== "video") return warn("滑動內容只能用在影片片段（圖片沒有其他畫面）");
    const fps = frameRate(project, media.fps);
    const base = slipping && slipping.id === item.id && Date.now() - slipping.at < 1500 ? slipping.in : Number(item.in || 0);
    const hi = Math.max(0, Number(media.duration || 0) - cur.length * clipSpeed(item, "video"));
    const target = stepFrame(base, fps, dir, frames);
    const next = dir > 0 ? Math.min(target, hi) : Math.max(target, 0);
    if (dir > 0 ? next <= base + 1e-3 : next >= base - 1e-3) return warn(edge);
    slipping = { id: item.id, in: next, at: Date.now() };
    ops([{ op: "overlay.update", id: item.id, patch: { in: round(next, 3) } }], { label: "滑動內容", coalesce: `${item.id}:slip-frame` });
    return;
  }
  const clip = cur.clip;
  if (!clip || clip.source !== "video") return warn("滑動內容只能用在影片鏡頭");
  const fps = frameRate(project, clip.take.fps);
  const by = clamp((stepFrame(clip.in, fps, dir, frames) - clip.in) / clip.speed, ...slipRange(clip));
  if (Math.abs(by) < 1e-3) return warn(edge);
  editCmd({ cmd: "slip", id: clip.shot.id, by: round(by, 4) }, { coalesce: `${clip.shot.id}:slip-frame` });
}

// ---------------------------------------------------------------- keyframes
// A key at t (timeline seconds) holding what the clip shows and plays there. A selected shot takes one on its
// own sound only (the 原聲 volume); captions take none.
export function addKeyframe(project, clips, sel, t = clock.time) {
  const cur = sel ? current(project, clips, sel) : null;
  if (!cur || (!KEYABLE.includes(cur.type) && cur.type !== "shot")) return warn("先選取上方畫面、音訊、調整圖層或原聲的片段；字幕不能加關鍵幀");
  if (cur.type === "shot" && !(cur.clip && cur.clip.source === "video" && cur.clip.take.hasAudio && !cur.item.audioDetached)) {
    return warn("鏡頭只能在原聲上加音量關鍵幀；這個鏡頭沒有原聲或原聲已分離");
  }
  if (t < cur.start - 1e-3 || t > cur.start + cur.length + 1e-3) return warn("播放頭不在選取的片段上");
  editCmd({ cmd: "keyframe", type: cur.type, id: cur.item.id, t: round(t, 3) }).then((res) => {
    if (res) toast(`已在 ${fmtTime(clamp(t, cur.start, cur.start + cur.length))} 加入關鍵幀`, { id: "tl-key", duration: 1500 });
  });
}

export function toggleKeyPanel(sel) {
  if (!sel || (!KEYABLE.includes(sel.type) && sel.type !== "shot")) return warn("先選取上方畫面、音訊、調整圖層或原聲的片段");
  setState({ keyPanel: !getState().keyPanel });
}

// Keys from the shortcut table that have no feature behind them yet (GAPS.md).
export const notYet = (what) => toast(`「${what}」還沒有支援`, { level: "warn" });
