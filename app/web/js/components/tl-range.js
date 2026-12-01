// The range tool (R, lib/keymap.js "edit.toolRange"): one shot. One drag on a track marks the I/O range
// (editRange) and selects the clips of that row it covers, then the tool goes back to the one before it;
// S (tl-commands.js muteRange) can then silence the range. A click without a drag, Escape during the drag
// or R again goes back without changing anything. Snapping works as for other drags (Alt skips it).
import { getState, setState } from "../lib/store.js";
import { round } from "../lib/format.js";
import { dragPointer } from "./tl-tracks.js";

let before = "select";

// R: into the range tool, remembering the tool to go back to; pressed again, back without a range.
export function toggleRangeTool() {
  const tool = getState().editTool;
  if (tool === "range") return setState({ editTool: before });
  before = tool || "select";
  setState({ editTool: "range" });
}

const leave = () => {
  if (getState().editTool === "range") setState({ editTool: before });
};

const span = (a, b) => ({ in: round(Math.max(0, Math.min(a, b)), 3), out: round(Math.max(a, b), 3) });

// The selection for the clips of the row under the drag that the range covers ([data-sel] "type:id"), the one
// covered most as the selected item and the rest selected together with it; {} when none is.
function covered(rowEl, r, timeAt) {
  const hits = [...rowEl.querySelectorAll("[data-sel]")].map((el) => {
    const box = el.getBoundingClientRect();
    const [type, id] = el.dataset.sel.split(":");
    return { type, id, cover: Math.min(r.out, timeAt(box.right)) - Math.max(r.in, timeAt(box.left)) };
  }).filter((h) => h.cover > 0.01);
  if (!hits.length) return {};
  const main = hits.reduce((a, b) => (b.cover > a.cover ? b : a));
  const ids = [...new Set(hits.filter((h) => h.type === main.type).map((h) => h.id))];
  const many = ids.length > 1 ? ids : null;
  const base = { editSel: { type: main.type, id: main.id }, audioSel: null, clipSel: null };
  if (main.type === "shot") return { ...base, focus: main.id, selected: ids };
  if (main.type === "audio") return { ...base, audioSel: many };
  return main.type === "overlay" || main.type === "adjust" || main.type === "caption" ? { ...base, clipSel: many } : base;
}

// A press on a track while the range tool is on (timeline.js onCanvasDown); false when it is not on a track
// (the ruler and the track labels work as usual). sc is the scrolling lanes, labelW the track label column,
// pps pixels per second and snap(t, ev) as makeSnap.
export function rangeDown(e, { sc, labelW, pps, snap }) {
  const lane = e.target.closest && e.target.closest(".tl-lane");
  const rowEl = lane && lane.closest(".tl-row");
  if (e.button !== 0 || !rowEl) return false;
  const timeAt = (x) => Math.max(0, (x - sc.getBoundingClientRect().left - labelW + sc.scrollLeft) / pps);
  const old = getState().editRange;
  const t0 = snap(timeAt(e.clientX), e);
  dragPointer(e, {
    onMove: (dx, ev) => setState({ editRange: span(t0, snap(timeAt(ev.clientX), ev)) }),
    onEnd: (moved, ev, cancelled) => {
      const r = moved && !cancelled ? span(t0, snap(timeAt(ev.clientX), ev)) : null;
      if (moved) {
        // The click that follows the drag must not reach a clip (it would select that clip alone).
        const stop = (c) => c.stopPropagation();
        window.addEventListener("click", stop, { capture: true, once: true });
        setTimeout(() => window.removeEventListener("click", stop, { capture: true }), 0);
      }
      if (r && r.out - r.in >= 0.01) setState({ editRange: r, ...covered(rowEl, r, timeAt) });
      else setState({ editRange: old });
      leave();
    },
  });
  return true;
}
