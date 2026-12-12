// The shot inspector's 剪輯 tab shows two categories at once, one above the other, each in its own scroll
// (insp-edit.js). Which two, and how much of the height the upper one takes, belong to this viewer.
import { getState, setState } from "./store.js";

const KEY = "vc.insp.editPanes";
export const EDIT_CATS = ["picture", "color", "mask", "sound", "time", "mark"];
const DEFAULT = Object.freeze({ top: "picture", bottom: "sound", ratio: 0.5 });
export const RATIO_MIN = 0.15;
export const RATIO_MAX = 0.85;

let saved = null;

function load() {
  if (saved) return saved;
  saved = DEFAULT;
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "null");
    if (v && EDIT_CATS.includes(v.top) && EDIT_CATS.includes(v.bottom) && v.top !== v.bottom) {
      const ratio = Number(v.ratio);
      saved = Object.freeze({ top: v.top, bottom: v.bottom, ratio: ratio >= RATIO_MIN && ratio <= RATIO_MAX ? ratio : DEFAULT.ratio });
    }
  } catch {
    // Unreadable choice: start from the default layout.
  }
  return saved;
}

export function editPanes(state) {
  return state.editPanes || load();
}

function save(patch) {
  const next = { ...editPanes(getState()), ...patch };
  setState({ editPanes: next });
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // Convenience only; the layout still holds for this session.
  }
}

// `pane` ("top" | "bottom") shows `cat`; when the other pane showed it, the two swap.
export function pickEditCat(pane, cat) {
  const cur = editPanes(getState());
  const other = pane === "top" ? "bottom" : "top";
  if (cur[pane] === cat) return;
  save(cur[other] === cat ? { [pane]: cat, [other]: cur[pane] } : { [pane]: cat });
}

// A command that opens the 剪輯 tab for one control (speed, the source sound, the transition) makes sure a pane
// shows its category: left where it is, else put in the lower pane.
export function showEditCat(cat) {
  const cur = editPanes(getState());
  if (cur.top !== cat && cur.bottom !== cat) save({ bottom: cat });
}

export function setEditRatio(ratio) {
  save({ ratio: Math.round(Math.min(RATIO_MAX, Math.max(RATIO_MIN, ratio)) * 1000) / 1000 });
}
