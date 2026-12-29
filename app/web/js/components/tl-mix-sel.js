// Clips of different kinds selected together on the timeline (shots with their captions, sound, upper-track clips
// and adjustment layers), so a stretch across the rows can be copied into another project. The marquee makes the set
// (tl-marquee.js); while it holds, Ctrl+click adds or takes out a clip of any kind. store.mixSel counts only while
// editSel is still the object it was made with, so any other pick drops it without having to know about it.
// lib/paste-set.js copies and pastes the set, mix-panel.js lists it.
import { getState, setState } from "../lib/store.js";

// Every kind on the timeline: its list in the project, its name and how a number of them is counted.
export const KINDS = {
  shot: { list: "shots", name: "鏡頭", unit: "個鏡頭" },
  audio: { list: "audio", name: "音訊", unit: "段音訊" },
  overlay: { list: "overlays", name: "上方畫面", unit: "個上方畫面" },
  adjust: { list: "adjustments", name: "調整圖層", unit: "個調整圖層" },
  caption: { list: "captions", name: "字幕", unit: "句字幕" },
};
const CLIP_SEL_TYPES = ["overlay", "adjust", "caption"];
const keyOf = (type, id) => `${type}:${id}`;

// {anchor, items: [{type, id}], keys: Set of "type:id"} while clips of several kinds are selected together, else null.
export const multiMix = (s) => (s.mixSel && s.editSel && s.mixSel.anchor === s.editSel ? s.mixSel : null);
export const inMix = (mix, type, id) => mix.keys.has(keyOf(type, id));

// The store patch that selects item id of `type` (any timeline kind, shots and audio included) with ids (all of
// that type, id among them) selected together. Used by the range tool (tl-range.js) and the marquee.
export function selectionOf(type, id, ids) {
  const many = ids.length > 1 ? ids : null;
  const base = { editSel: { type, id }, audioSel: null, clipSel: null, mixSel: null };
  if (type === "shot") return { ...base, focus: id, selected: ids };
  if (type === "audio") return { ...base, audioSel: many };
  return CLIP_SEL_TYPES.includes(type) ? { ...base, clipSel: many } : base;
}

// The store patch that selects all of `items` ([{type, id}], one or more) with `main` (one of them) as the selected
// one. Items of a single kind become that kind's own selection.
export function selectItems(items, main = items[0]) {
  const byKey = new Map(items.map((x) => [keyOf(x.type, x.id), { type: x.type, id: x.id }]));
  const list = [...byKey.values()];
  if (list.every((x) => x.type === main.type)) return selectionOf(main.type, main.id, list.map((x) => x.id));
  const editSel = { type: main.type, id: main.id };
  const shots = list.filter((x) => x.type === "shot").map((x) => x.id);
  return {
    editSel, audioSel: null, clipSel: null, mixSel: { anchor: editSel, items: list, keys: new Set(byKey.keys()) },
    ...(shots.length ? { selected: shots, focus: main.type === "shot" ? main.id : shots[0] } : {}),
  };
}

// Everything selected on the timeline now, as [{type, id}] (the selected one alone when it has no company).
export function selectedItems(s = getState()) {
  const mix = multiMix(s);
  if (mix) return mix.items;
  if (!s.editSel) return [];
  const { type, id } = s.editSel;
  const set = type === "shot" ? s.selected : type === "audio" ? s.audioSel : s.clipSel;
  return (set && set.includes(id) ? set : [id]).map((x) => ({ type, id: x }));
}

// Ctrl+click while clips of several kinds are selected: add this one or take it out. False when no such set holds
// (the kind's own Ctrl+click takes over).
export function toggleMix(type, id) {
  const s = getState();
  const mix = multiMix(s);
  if (!mix) return false;
  const out = inMix(mix, type, id);
  const items = out ? mix.items.filter((x) => x.type !== type || x.id !== id) : [...mix.items, { type, id }];
  const main = out && s.editSel.type === type && s.editSel.id === id ? items[0] : s.editSel;
  setState(selectItems(items, main));
  return true;
}

// The selected items of one kind still in the project, in the project's order.
export const mixOf = (project, mix, type) => (project[KINDS[type].list] || []).filter((x) => inMix(mix, type, x.id));

// "6 個鏡頭、8 句字幕、2 段音訊" for a list of {type}.
export function countText(items) {
  return Object.entries(KINDS)
    .map(([type, k]) => [items.filter((x) => x.type === type).length, k.unit])
    .filter(([n]) => n)
    .map(([n, unit]) => `${n} ${unit}`)
    .join("、");
}
