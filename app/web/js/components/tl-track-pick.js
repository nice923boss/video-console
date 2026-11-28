// The keys that select by track at the playhead (lib/keymap.js "edit.pick*" and "edit.trackUp/Down"): 1 字幕,
// 2 上層軌, 3 畫面, 4 聲音, pressed again for the next row of that kind; Alt+↑ and Alt+↓ the clip under the playhead
// on the nearest row above or below. The rows and the picking are lib/track-select.js.
import { setState } from "../lib/store.js";
import { clock } from "../lib/clock.js";
import { focusShot } from "../lib/actions.js";
import { trackRows, selRow, pickGroup, stepRow } from "../lib/track-select.js";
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

// Selects as a click on the clip does; the 原聲 row opens the shot's 剪輯 tab (its volume), as a click there does.
function select({ row, item }) {
  const sel = { type: row.type, id: item.id };
  lastRow = { key: row.key, ...sel };
  setState({ editSel: sel, audioSel: null, clipSel: null });
  if (row.type === "shot") focusShot(item.id, row.key === "source-audio" ? { tab: "edit" } : {});
  const css = `${row.key === "source-audio" ? ".tl-source" : ""}[data-sel="${sel.type}:${sel.id}"]`;
  requestAnimationFrame(() => showRow(css));
}

// The rows in sight: shy rows folded away on the timeline (lib/shy.js) are skipped.
const rowsInSight = (project, clips) => unfoldedRows(trackRows(project, clips),
  shyOf(readPref(SHY_PREF, {}, validShyPrefs), project.id));

// group: "caption", "upper", "video" or "audio" (lib/track-select.js TRACK_GROUPS).
export function pickTrack(project, clips, sel, group) {
  const rows = rowsInSight(project, clips);
  const hit = pickGroup(rows, group, clock.time, selRow(rows, sel, lastRow));
  return hit ? select(hit) : warn(NONE[group]);
}

// dir: -1 the row above, 1 the row below.
export function stepTrack(project, clips, sel, dir) {
  const rows = rowsInSight(project, clips);
  const hit = stepRow(rows, selRow(rows, sel, lastRow), dir, clock.time);
  return hit ? select(hit) : warn(`${dir < 0 ? "上方" : "下方"}的軌道在播放頭位置都沒有片段`);
}
