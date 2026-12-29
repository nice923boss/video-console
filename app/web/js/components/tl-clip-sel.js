// Upper-track clips, adjustment layers and captions selected together on the timeline: Ctrl+click adds or removes
// one, Shift+click takes a range on one track or caption row (by start time). Delete, Shift+Delete and V act on all
// of them (tl-commands.js together); edit-props.js lists them, and captions dragged together move together
// (tl-tracks.js CaptionTrack). Works like tl-audio-sel.js does for audio clips.
import { setState, getState } from "../lib/store.js";
import { selectItems, toggleMix } from "./tl-mix-sel.js";

const LISTS = { overlay: "overlays", adjust: "adjustments", caption: "captions" };
export const CLIP_SEL_TYPES = Object.keys(LISTS);

// The ids selected together (two or more) when the selected item is an upper-track clip, adjustment layer or
// caption among them, else null: picking anything else since then drops the set.
export const multiClip = (s) => (s.clipSel && s.editSel && LISTS[s.editSel.type] && s.clipSel.includes(s.editSel.id)
  ? s.clipSel : null);

// Ctrl+click: add the clip to the ones selected together, or take it out. A clip of the other kind starts over,
// unless clips of several kinds are selected already (tl-mix-sel.js).
export function toggleClipSel(type, id) {
  if (toggleMix(type, id)) return;
  const s = getState();
  const same = s.editSel && s.editSel.type === type;
  const cur = same ? multiClip(s) || [s.editSel.id] : [];
  const next = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id];
  if (!next.length) return setState({ editSel: null, clipSel: null });
  const keep = same && next.includes(s.editSel.id) ? s.editSel.id : next[next.length - 1];
  setState({ editSel: { type, id: keep }, clipSel: next.length > 1 ? next : null });
}

// The track an item sits on: an upper-track clip's picture track, a caption's row ("main" when its track is not one
// of the project's caption rows, as tl-tracks.js rowCaptions reads it); adjustment layers share one lane.
function trackOf(project, type, item) {
  if (type === "overlay") return item.layer || "";
  if (type !== "caption") return "adjust";
  return (project.captionTracks || []).some((t) => t.id === item.track) ? item.track : "main";
}

// Shift+click: every clip on the track from the selected one to this one, by start time. The selected one
// stays the anchor for the next Shift+click; with nothing of this kind selected on the track, just this one.
export function rangeClipSel(project, type, item) {
  const s = getState();
  const list = project[LISTS[type]] || [];
  const anchor = s.editSel && s.editSel.type === type && list.find((x) => x.id === s.editSel.id);
  const track = trackOf(project, type, item);
  if (!anchor || trackOf(project, type, anchor) !== track) return setState({ editSel: { type, id: item.id }, clipSel: null });
  const at = (x) => Number(x.start || 0);
  const [lo, hi] = [Math.min(at(anchor), at(item)), Math.max(at(anchor), at(item))];
  const ids = list.filter((x) => trackOf(project, type, x) === track && at(x) >= lo && at(x) <= hi).map((x) => x.id);
  setState({ clipSel: ids.length > 1 ? ids : null });
}

// A click without dragging on an upper-track clip, adjustment layer or caption, with the modifiers held.
export function clickClip(ev, project, type, item) {
  if (ev && (ev.ctrlKey || ev.metaKey)) toggleClipSel(type, item.id);
  else if (ev && ev.shiftKey) rangeClipSel(project, type, item);
  else setState({ editSel: { type, id: item.id }, clipSel: null });
}

// The marquee (tl-marquee.js): the store patch for the items under the box ({ type, id, left }), all of them whatever
// their kinds, the leftmost as the selected one; before: items ({ type, id }) selected earlier to keep too.
export function marqueeSelection(hits, before = []) {
  if (!hits.length) return null;
  const mine = [...hits].sort((a, b) => a.left - b.left);
  return selectItems([...before, ...mine], mine[0]);
}
