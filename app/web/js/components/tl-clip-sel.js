// Upper-track clips, adjustment layers and captions selected together on the timeline: Ctrl+click adds or removes
// one, Shift+click takes a range on one track or caption row (by start time). Delete, Shift+Delete and V act on all
// of them (tl-commands.js together); edit-props.js lists them, and captions dragged together move together
// (tl-tracks.js CaptionTrack). Works like tl-audio-sel.js does for audio clips.
import { setState, getState } from "../lib/store.js";

const LISTS = { overlay: "overlays", adjust: "adjustments", caption: "captions" };
export const CLIP_SEL_TYPES = Object.keys(LISTS);

// The ids selected together (two or more) when the selected item is an upper-track clip, adjustment layer or
// caption among them, else null: picking anything else since then drops the set.
export const multiClip = (s) => (s.clipSel && s.editSel && LISTS[s.editSel.type] && s.clipSel.includes(s.editSel.id)
  ? s.clipSel : null);

// Ctrl+click: add the clip to the ones selected together, or take it out. A clip of the other kind starts over.
export function toggleClipSel(type, id) {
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

// The store patch that selects item id of `type` (any timeline kind, shots and audio included) with ids (all of
// that type, id among them) selected together. Used by the range tool (tl-range.js) and the marquee.
export function selectionOf(type, id, ids) {
  const many = ids.length > 1 ? ids : null;
  const base = { editSel: { type, id }, audioSel: null, clipSel: null };
  if (type === "shot") return { ...base, focus: id, selected: ids };
  if (type === "audio") return { ...base, audioSel: many };
  return LISTS[type] ? { ...base, clipSel: many } : base;
}

// The marquee (tl-marquee.js): the store patch for the items under the box ({ type, id, left }), keeping the kind
// with the most of them, its leftmost item as the selected one; before(type) gives ids of that kind to keep too.
export function marqueeSelection(hits, before = () => []) {
  if (!hits.length) return null;
  const count = (t) => hits.filter((h) => h.type === t).length;
  const type = [...new Set(hits.map((h) => h.type))].reduce((a, b) => (count(b) > count(a) ? b : a));
  const mine = hits.filter((h) => h.type === type).sort((a, b) => a.left - b.left);
  const ids = [...new Set([...before(type), ...mine.map((h) => h.id)])];
  return selectionOf(type, mine[0].id, ids);
}
