// The keys that select by track at the playhead (lib/keymap.js "edit.pick*" and "edit.trackUp/Down"): 1 字幕,
// 2 上層軌, 3 畫面, 4 聲音, pressed again for the next row of that kind; Alt+↑ and Alt+↓ the clip under the playhead
// on the nearest row above or below, Alt+↓ from the top row with nothing selected. The rows and the picking are
// lib/track-select.js. A caption picked by 1 hands the keys to its text box on the right, where Esc hands them back
// (views/edit.js).
import { setState } from "../lib/store.js";
import { clock } from "../lib/clock.js";
import { focusShot } from "../lib/actions.js";
import { showEditCat } from "../lib/edit-panes.js";
import { trackRows, selRow, pickGroup, stepRow, stepFrom } from "../lib/track-select.js";
import { readPref } from "../lib/prefs.js";
import { SHY_PREF, validShyPrefs, shyOf, unfoldedRows } from "../lib/shy.js";
import { toast } from "./toast.js";

const NONE = {
  caption: "播放頭位置沒有字幕",
  upper: "播放頭位置的上層軌沒有片段",
  video: "播放頭位置沒有鏡頭",
  audio: "播放頭位置沒有原聲、配音或音訊",
};

// {key, type, id}: the row a key last picked, so a shot picked on the 原聲 row counts as there for the next key.
let lastRow = null;

const warn = (text) => toast(text, { level: "warn", id: "track-pick", duration: 2200 });

// Scrolls the timeline up or down until the picked clip's row shows below the sticky ruler. Never sideways: the clip is
// under the playhead, and scrollIntoView on a clip wider than the view pulled the playhead off screen.
export function showRow(css) {
  const el = document.querySelector(css);
  const sc = el && el.closest(".tl-scroll");
  if (!sc) return;
  const box = sc.getBoundingClientRect();
  const top = box.top + sc.clientTop + (sc.querySelector(".tl-row-ruler")?.offsetHeight || 0);
  const bottom = box.top + sc.clientTop + sc.clientHeight;
  const r = el.getBoundingClientRect();
  if (r.top < top) sc.scrollTop -= top - r.top;
  else if (r.bottom > bottom) sc.scrollTop += Math.min(r.bottom - bottom, r.top - top);
}

// The caption text box on the right once the panel shows the picked caption, with the text cursor after its last word.
function focusCaptionText() {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const el = document.querySelector(".insp-cap-text");
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }));
}

// Selects as a click on the clip does; the 原聲 row opens the shot's 剪輯 tab (its volume), as a click there does.
// typeIn: a picked caption's text box takes the keys, so typing fixes the line at once.
function select({ row, item }, typeIn = false) {
  const sel = { type: row.type, id: item.id };
  lastRow = { key: row.key, ...sel };
  setState({ editSel: sel, audioSel: null, clipSel: null });
  if (row.type === "shot" && row.key === "source-audio") showEditCat("sound");
  if (row.type === "shot") focusShot(item.id, row.key === "source-audio" ? { tab: "edit" } : {});
  const css = `${row.key === "source-audio" ? ".tl-source" : ""}[data-sel="${sel.type}:${sel.id}"]`;
  requestAnimationFrame(() => showRow(css));
  if (typeIn && row.type === "caption") focusCaptionText();
}

// The rows in sight: shy rows folded away on the timeline (lib/shy.js) are skipped.
const rowsInSight = (project, clips) => unfoldedRows(trackRows(project, clips),
  shyOf(readPref(SHY_PREF, {}, validShyPrefs), project.id));

// group: "caption", "upper", "video" or "audio" (lib/track-select.js TRACK_GROUPS).
export function pickTrack(project, clips, sel, group) {
  const rows = rowsInSight(project, clips);
  const hit = pickGroup(rows, group, clock.time, selRow(rows, sel, lastRow));
  return hit ? select(hit, group === "caption") : warn(NONE[group]);
}

// The row the timeline selection sits on, for ↑ and ↓ (components/player.js): every row, shy ones too, since a clip
// selected before its row was folded is still selected. null with nothing selected or a clip on no row (deleted).
export function selectedRow(project, clips, sel) {
  if (!sel) return null;
  const rows = trackRows(project, clips);
  return rows[selRow(rows, sel, lastRow)] || null;
}

// dir: -1 the row above, 1 the row below. The text cursor stays where it is, unlike 1 on a caption.
export function stepTrack(project, clips, sel, dir) {
  const rows = rowsInSight(project, clips);
  const hit = stepRow(rows, stepFrom(rows, sel, dir, lastRow), dir, clock.time);
  return hit ? select(hit) : warn(`${dir < 0 ? "上方" : "下方"}的軌道在播放頭位置都沒有片段`);
}
