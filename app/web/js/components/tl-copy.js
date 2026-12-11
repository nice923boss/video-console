// Alt+drag on the timeline copies a clip: Alt held as a clip's move starts leaves the original where it is and puts
// a copy where the clip is let go, one undo step. The original then counts as a clip in the way and as a snap point,
// and snapping stays on while Alt is held (for other drags Alt skips it). The drags are in tl-tracks.js (shots,
// upper-track clips, captions, soundtrack clips) and tl-adjust.js; the copies are made here.
import { html } from "../lib/h.js";
import { setState } from "../lib/store.js";
import { ops } from "../lib/actions.js";
import { newId, round } from "../lib/format.js";
import { ownMedia } from "../lib/own-media.js";
import { audioMedia } from "../lib/sequence.js";
import { Icon } from "./icons.js";

export const COPY = "複製：";

export const copySnapper = (ctx) => {
  const snap = ctx.snapper({});
  return (t) => snap(t);
};

// The copy's outline while it is dragged; `cls` gives it its lane's place and height.
export function Ghost({ cls, left, width, dy, style = "", label, blocked, children }) {
  return html`<div class=${`${cls} is-ghost${blocked ? " is-blocked" : ""}`}
    style=${`left:${left}px;width:${Math.max(4, width)}px${dy ? `;transform:translateY(${dy}px)` : ""}${style}`}>
    <span class="tl-ghost-label"><${Icon} name="copy" size=${12} /><span>${label}</span></span>${children}
  </div>`;
}

// An upper-track clip at `at` ({start, layer}, layer "new" for a new track). A p5 or name card copy gets a library
// item of its own (lib/own-media.js), so editing its words leaves the original alone.
export function copyOverlay(project, item, at) {
  const own = ownMedia(project, item.mediaId);
  const list = [...own.ops];
  let layer = at.layer;
  if (layer === "new") {
    layer = newId("l");
    list.push({ op: "layer.add", layer: { id: layer } });
  }
  const id = newId("o");
  list.push({ op: "overlay.add", item: { ...item, id, layer, mediaId: own.mediaId, start: at.start } });
  return ops(list, { label: "複製上方畫面" }).then((res) => {
    if (res) setState({ editSel: { type: "overlay", id }, clipSel: null });
    return res;
  });
}

// Captions `dt` seconds on, each on its own row, with their voice-overs; the copies end up selected. The shot's own
// caption stays one per shot, so a copy is not bound to the shot.
export function copyCaptions(project, group, dt, anchor) {
  const list = [];
  const ids = new Map();
  for (const c of group) {
    const { shot, ...rest } = c;
    const id = newId("c");
    ids.set(c.id, id);
    list.push({ op: "caption.add", item: { ...rest, id, start: round(Number(c.start) + dt, 3), end: round(Number(c.end) + dt, 3) } });
    for (const vo of (project.audio || []).filter((a) => a.captionId === c.id && audioMedia(project, a))) {
      list.push({ op: "audio.add", item: { ...vo, id: newId("a"), captionId: id, start: round(Number(vo.start || 0) + dt, 3) } });
    }
  }
  const label = group.length > 1 ? `複製 ${group.length} 句字幕` : "複製字幕";
  return ops(list, { label }).then((res) => {
    if (res) setState({ editSel: { type: "caption", id: ids.get(anchor) }, clipSel: group.length > 1 ? [...ids.values()] : null });
    return res;
  });
}

// A soundtrack clip at `start` on `track`. The copy is a plain clip: the caption's voice-over or the shot's sound
// stays with the original.
export function copyAudio(item, start, track) {
  const { captionId, shotId, ...rest } = item;
  const id = newId("a");
  return ops([{ op: "audio.add", item: { ...rest, id, start, track } }], { label: "複製音訊" }).then((res) => {
    if (res) setState({ editSel: { type: "audio", id }, audioSel: null });
    return res;
  });
}

export function copyAdjust(item, start) {
  const id = newId("adj");
  return ops([{ op: "adjust.add", item: { ...item, id, start } }], { label: "複製調整圖層" }).then((res) => {
    if (res) setState({ editSel: { type: "adjust", id }, clipSel: null });
    return res;
  });
}
