// Marquee with the select tool: a drag that starts on an empty part of a lane draws a box across rows, and the
// clips it touches are selected together (audio clips, upper-track clips, adjustment layers, captions or shots;
// with several kinds under the box, the kind with the most clips). Ctrl+drag adds to the clips of that kind
// already selected. A press without a drag works as before: it deselects and moves the playhead
// (timeline.js onLaneDown). Escape during the drag leaves the selection as it was.
import { getState, setState } from "../lib/store.js";
import { dragPointer } from "./tl-tracks.js";
import { multiAudio } from "./tl-audio-sel.js";
import { multiClip, marqueeSelection } from "./tl-clip-sel.js";

const boxOf = (a, b, lim) => ({
  left: Math.max(lim.left, Math.min(a.x, b.x)), right: Math.min(lim.right, Math.max(a.x, b.x)),
  top: Math.max(lim.top, Math.min(a.y, b.y)), bottom: Math.min(lim.bottom, Math.max(a.y, b.y)),
});

// The items ([data-sel] "type:id") whose box meets r, once each (a shot shows on the picture and source rows).
function hitsIn(canvas, r) {
  const seen = new Map();
  for (const el of canvas.querySelectorAll("[data-sel]")) {
    const b = el.getBoundingClientRect();
    if (seen.has(el.dataset.sel) || b.right <= r.left || b.left >= r.right || b.bottom <= r.top || b.top >= r.bottom) continue;
    const [type, id] = el.dataset.sel.split(":");
    seen.set(el.dataset.sel, { type, id, left: b.left });
  }
  return [...seen.values()];
}

// The ids of `type` selected before the drag, for Ctrl+drag.
function selectedOf(type) {
  const s = getState();
  if (!s.editSel || s.editSel.type !== type) return [];
  if (type === "audio") return multiAudio(s) || [s.editSel.id];
  if (type === "shot") return s.selected && s.selected.length ? s.selected : [s.editSel.id];
  return multiClip(s) || [s.editSel.id];
}

// A press on an empty part of a lane with the select tool. lanes is the visible part of the track lanes (client
// coordinates, track labels left out); click() runs for a press without a drag.
export function marqueeDown(e, { canvas, lanes, click }) {
  const p0 = { x: e.clientX, y: e.clientY };
  const add = e.ctrlKey || e.metaKey;
  let el = null;
  let r = null;
  dragPointer(e, {
    axis: "xy",
    onMove: (dx, ev) => {
      r = boxOf(p0, { x: ev.clientX, y: ev.clientY }, lanes);
      if (!el) {
        el = document.createElement("div");
        el.className = "tl-marquee";
        document.body.appendChild(el);
      }
      Object.assign(el.style, { left: `${r.left}px`, top: `${r.top}px`,
        width: `${Math.max(0, r.right - r.left)}px`, height: `${Math.max(0, r.bottom - r.top)}px` });
    },
    onEnd: (moved, ev, cancelled) => {
      if (el) el.remove();
      if (!moved) return void click();
      // The click that follows the drag must not reach a clip (it would select that clip alone).
      const stop = (c) => c.stopPropagation();
      window.addEventListener("click", stop, { capture: true, once: true });
      setTimeout(() => window.removeEventListener("click", stop, { capture: true }), 0);
      if (cancelled || !r) return;
      const sel = marqueeSelection(hitsIn(canvas, r), add ? selectedOf : undefined);
      if (sel) setState(sel);
      else if (!add) setState({ editSel: null, audioSel: null, clipSel: null });
    },
  });
}
