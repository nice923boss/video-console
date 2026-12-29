// Right-click on the edit timeline: each kind of clip gets a menu of what can be done to it, in place of the
// browser's own menu, which also stays away from the rest of the timeline (text fields keep theirs).
// The items run the same commands as the timeline keys, on the clip that was right-clicked.
import { ops, deleteShots, updateShot, focusShot } from "../lib/actions.js";
import { getState, setState } from "../lib/store.js";
import { clock } from "../lib/clock.js";
import { keyLabel } from "../lib/keymap.js";
import { rippleOps } from "../lib/ripple.js";
import { copyItem, cutItem, pasteItem, copyAttrs, pasteAttrs } from "./tl-clipboard.js";
import { splitAtPlayhead, closeSlideGap } from "./tl-edit.js";
import { slideGapLayer } from "../lib/slide-gap.js";
import {
  current, OFF_FIELD, KEYABLE, toggleEnabled, together, rangeFromClip, freezeFrame, detachAudio, reverseClip, isReverse,
  focusSpeed, addKeyframe, toggleFull, selectedWith,
} from "./tl-commands.js";
import { openMenu } from "./overlay.js";
import { replaceClip, swapOverlay } from "../lib/jobs-actions.js";
import { resetAttrs } from "../dialogs/reset-attrs.js";
import { multiAudio } from "./tl-audio-sel.js";
import { multiClip } from "./tl-clip-sel.js";
import { multiMix, inMix, selectItems, countText } from "./tl-mix-sel.js";
import { liftSelected, dropSelected } from "./tl-lift.js";
import { labelColors } from "./insp-content.js";

const LISTS = { caption: "captions", audio: "audio", overlay: "overlays", adjust: "adjustments" };
const NAMES = { shot: "鏡頭", audio: "音訊片段", overlay: "上方畫面", caption: "字幕", adjust: "調整圖層" };
const OFF_LABELS = { disabled: ["停用片段", "啟用片段"], muted: ["靜音", "取消靜音"], hidden: ["隱藏", "顯示"] };
const PLAYHEAD_OFF = "先把播放頭移到這個片段上";
const MANY = { audio: "段音訊", overlay: "個片段", adjust: "個調整圖層", caption: "句字幕" };
const EPS = 1e-3;

// Delete and Shift+Delete take every clip Shift or Ctrl+clicked together with `sel` (tl-commands together).
const ids = (project, sel) => together(project, sel, { id: sel.id }).map((x) => x.id);

// Clips of several kinds selected together with `sel` (tl-mix-sel.js), else null.
function mixedWith(project, sel) {
  const mix = multiMix(getState());
  return mix && inMix(mix, sel.type, sel.id) ? selectedWith(project, sel) : null;
}

// The whole set in one undo step. With shots in it the usual question comes first and the rest goes along.
function deleteMixed(items, { ripple = false } = {}) {
  const shots = items.filter((x) => x.type === "shot").map((x) => x.item.id);
  const others = items.filter((x) => x.type !== "shot").map((x) => ({ op: `${x.type}.delete`, id: x.item.id }));
  if (shots.length) deleteShots(shots, { ripple, others, what: countText(items) });
  else ops(others, { label: `刪除 ${items.length} 個片段` });
  return true;
}

export function deleteSelection(project, sel) {
  if (!sel) return false;
  const mixed = mixedWith(project, sel);
  if (mixed) return deleteMixed(mixed);
  if (sel.type === "shot") deleteShots(ids(project, sel));
  else if (sel.type === "caption") {
    const list = ids(project, sel);
    ops(list.map((id) => ({ op: "caption.delete", id })), { label: list.length > 1 ? `刪除 ${list.length} 句字幕` : "刪除字幕" });
  } else if (sel.type === "audio") {
    const list = ids(project, sel);
    ops(list.map((id) => ({ op: "audio.delete", id })), { label: list.length > 1 ? `移除 ${list.length} 段音訊` : "移除音軌" });
  } else if (sel.type === "overlay" || sel.type === "adjust") {
    const list = ids(project, sel);
    const [verb, one] = sel.type === "overlay" ? ["移除", "移除片段"] : ["刪除", "刪除調整圖層"];
    ops(list.map((id) => ({ op: `${sel.type}.delete`, id })), { label: list.length > 1 ? `${verb} ${list.length} ${MANY[sel.type]}` : one });
  } else return false;
  return true;
}

// `list` applied to the lists of `project`, so the next ripple works out its moves from where things are by then.
function applied(project, list) {
  const next = { ...project };
  for (const o of list) {
    const [type, verb] = o.op.split(".");
    const key = LISTS[type];
    const items = next[key] || [];
    next[key] = verb === "delete" ? items.filter((x) => x.id !== o.id) : items.map((x) => (x.id === o.id ? { ...x, ...o.patch } : x));
  }
  return next;
}

// Shift+Delete: what comes after the clip on its track moves back to close the gap. Several audio clips,
// upper-track clips, adjustment layers or captions go last first, each closing its own gap, as one undo step.
export function rippleDelete(project, sel) {
  if (!sel) return false;
  const mixed = mixedWith(project, sel);
  if (mixed && mixed.some((x) => x.type === "shot")) return deleteMixed(mixed, { ripple: true });
  if (sel.type === "shot") return deleteShots(ids(project, sel), { ripple: true }), true;
  const picked = mixed || selectedWith(project, sel);
  const many = picked.length > 1
    ? picked.map(({ type, item }) => ({ type, id: item.id, start: Number(item.start || 0) })).sort((a, b) => b.start - a.start)
    : [sel];
  let now = project;
  const list = [];
  for (const x of many) {
    const step = rippleOps(now, { type: x.type, id: x.id });
    if (!step) continue;
    list.push(...step);
    now = applied(now, step);
  }
  if (!list.length) return false;
  ops(list, { label: many.length > 1 ? `漣漪刪除 ${many.length} ${mixed ? "個片段" : MANY[sel.type]}` : "漣漪刪除" });
  return true;
}

// The picture commands of a shot: still frame, its sound, reverse and speed (video only), and the lift to an upper track.
function shotItems(cur, run, at) {
  const clip = cur.clip;
  const video = !!clip && clip.source === "video";
  const notVideo = video ? undefined : "只有影片鏡頭可以用";
  const detached = !!cur.item.audioDetached;
  return [
    { divider: true },
    { label: "取代片段…", icon: "swap", onClick: () => replaceClip(cur.item, cur.length),
      title: "從檔案選一段影片換掉這個鏡頭的畫面，可選保留原長度或使用整段素材" },
    { label: "添加靜幀（5 秒）", icon: "image", hint: keyLabel("edit.freeze"), onClick: run(freezeFrame),
      disabled: !video || !at, title: notVideo || (at ? "在播放頭插入 5 秒靜止畫面，後面的畫面接在靜幀之後" : PLAYHEAD_OFF) },
    { label: detached ? "還原原聲" : "分離原聲", icon: "music", hint: keyLabel("edit.detachAudio"), onClick: run(detachAudio),
      disabled: !detached && !(video && clip.take.hasAudio), title: detached || (video && clip.take.hasAudio) ? undefined : "這個鏡頭沒有原聲" },
    { label: "倒放", checked: video && isReverse(clip.take), hint: keyLabel("edit.reverseClip"), onClick: run(reverseClip),
      disabled: !video, title: notVideo },
    { label: "變速…", icon: "gauge", hint: keyLabel("edit.speed"), onClick: run(focusSpeed), disabled: !video, title: notVideo },
    { label: "移到上層軌", icon: "arrow-up", hint: keyLabel("edit.liftUp"), onClick: run(liftSelected), disabled: !(clip && clip.take),
      title: clip && clip.take ? "時間不變，原位留同長度的「空白」鏡頭，後面的鏡頭不動" : "這個鏡頭還沒有畫面" },
  ];
}

// An upper-track video clip's still goes on its own track; later clips there stay put, so it needs 5 s free.
function overlayItems(project, sel, cur, run, at) {
  const video = (project.media[cur.item.mediaId] || {}).kind === "video";
  return [
    { divider: true },
    { label: "更換畫面…", icon: "swap", onClick: () => swapOverlay(cur.item),
      title: "選一張圖片或一段影片換掉這個片段的畫面（例如重新修過的結尾圖），位置、大小、裁剪、調色與關鍵幀不變" },
    { label: "滿版", checked: together(project, sel, cur.item).every((x) => x.full), hint: keyLabel("edit.overlayFull"),
      onClick: run(toggleFull), title: "整張畫面放滿畫框；關掉回到原本的位置、大小、裁剪與旋轉" },
    { label: "添加靜幀（5 秒）", icon: "image", hint: keyLabel("edit.freeze"), onClick: run(freezeFrame), disabled: !video || !at,
      title: !video ? "只有影片片段可以用（圖片本來就是靜止畫面）" : at ? "在播放頭插入 5 秒靜止畫面，同一軌片段後面要有 5 秒空位" : PLAYHEAD_OFF },
    { label: "變速…", icon: "gauge", hint: keyLabel("edit.speed"), onClick: run(focusSpeed), disabled: !video,
      title: video ? undefined : "只有影片片段可以變速（圖片沒有速度）" },
    { label: "移回畫面軌", icon: "arrow-down", hint: keyLabel("edit.dropDown"), onClick: run(dropSelected),
      title: "下方是蓋得住它的「空白」鏡頭就補回那個位置，後面的鏡頭不動；否則插在最近的鏡頭交界，後面的鏡頭往後退" },
  ];
}

// A shot under a full-frame upper-track clip: its picture shows black while its sound plays.
function pictureItem(shot) {
  const hidden = !!shot.pictureHidden;
  return { label: hidden ? "顯示分鏡畫面" : "隱藏分鏡畫面（原聲保留）", icon: hidden ? "eye" : "eye-off",
    onClick: () => updateShot(shot.id, { pictureHidden: !hidden }, { label: hidden ? "顯示分鏡畫面" : "隱藏分鏡畫面" }) };
}

function colorItems(shot) {
  const now = shot.color ?? null;
  return [
    { divider: true },
    { header: "標籤顏色" },
    ...labelColors(getState().settings).map((c) => ({ label: c.label, swatch: c.value, checked: now === c.value,
      onClick: () => now !== c.value && updateShot(shot.id, { color: c.value }, { label: "修改標籤顏色" }) })),
  ];
}

// Audio clips take the same colours; a multi-selection is coloured together, in one undo step.
function audioColorItems(group) {
  const same = group.every((a) => (a.color ?? null) === (group[0].color ?? null));
  const now = same ? group[0].color ?? null : undefined;
  return [
    { divider: true },
    { header: "標籤顏色" },
    ...labelColors(getState().settings).map((c) => ({ label: c.label, swatch: c.value, checked: now === c.value,
      onClick: () => now !== c.value && ops(group.map((a) => ({ op: "audio.update", id: a.id, patch: { color: c.value } })),
        { label: group.length > 1 ? `${group.length} 段音訊修改標籤顏色` : "修改標籤顏色" }) })),
  ];
}

function clipItems(data, sel, cur) {
  const { project } = data();
  const run = (fn) => () => fn(data().project, data().clips, sel);
  const t = clock.time;
  const inside = t > cur.start + EPS && t < cur.start + cur.length - EPS;
  const at = t >= cur.start - EPS && t <= cur.start + cur.length + EPS;
  const field = OFF_FIELD[sel.type];
  const [offLabel, onLabel] = OFF_LABELS[field];
  const detachedSound = sel.type === "audio" && !!cur.item.shotId;
  // Matches toggleEnabled: the selected clips go off when any is on, else all come back on.
  const group = together(project, sel, cur.item);
  const allOff = !group.some((x) => !x[field]);
  const count = group.length > 1 ? `（${group.length} 個）` : "";
  return [
    { header: NAMES[sel.type] },
    ...(group.length > 1 ? [] : [{ label: "剪下", icon: "scissors", hint: keyLabel("edit.cut"), onClick: run(cutItem) }]),
    { label: `複製${count}`, icon: "copy", hint: keyLabel("edit.copy"), onClick: run(copyItem) },
    { label: "在播放頭貼上", icon: "clipboard", hint: keyLabel("edit.paste"), onClick: () => pasteItem(data().project, data().clips) },
    ...(sel.type === "shot" || sel.type === "audio" || sel.type === "overlay" ? [
      { label: "複製屬性", icon: "copy", hint: keyLabel("edit.copyAttrs"), onClick: run(copyAttrs) },
      { label: `貼上屬性${count}`, icon: "clipboard", hint: keyLabel("edit.pasteAttrs"), onClick: run(pasteAttrs) },
    ] : []),
    { label: `重設屬性…${count}`, icon: "undo", hint: keyLabel("edit.resetAttrs"), onClick: run(resetAttrs) },
    { label: "在播放頭分割", icon: "scissors", hint: keyLabel("edit.split"), onClick: run(splitAtPlayhead),
      disabled: !inside, title: inside ? undefined : PLAYHEAD_OFF },
    ...((sel.type === "shot" || sel.type === "overlay") && slideGapLayer(project, data().clips, sel, t) ? [{
      label: "縮短換頁停頓", icon: "scissors",
      hint: keyLabel("edit.closeSlideGap"), onClick: run(closeSlideGap),
      title: "從播放頭剪到下一張投影片開頭，所有軌道往前補，字幕接齊（播放頭先放在停頓裡）" }] : []),
    ...(sel.type === "shot" ? shotItems(cur, run, at) : []),
    ...(sel.type === "overlay" ? overlayItems(project, sel, cur, run, at) : []),
    ...(sel.type === "audio" ? [{ label: "變速…", icon: "gauge", hint: keyLabel("edit.speed"), onClick: run(focusSpeed),
      title: "播快或播慢，音調不變" }] : []),
    ...(detachedSound ? [{ label: "還原原聲", icon: "music", hint: keyLabel("edit.detachAudio"), onClick: run(detachAudio) }] : []),
    ...(KEYABLE.includes(sel.type) ? [{ label: "添加關鍵幀", icon: "diamond", hint: keyLabel("edit.keyframeAdd"),
      onClick: run(addKeyframe), disabled: !at, title: at ? undefined : PLAYHEAD_OFF }] : []),
    { divider: true },
    { label: `${allOff ? onLabel : offLabel}${count}`, icon: allOff ? "eye" : "eye-off", hint: keyLabel("edit.toggleEnabled"),
      onClick: run(toggleEnabled) },
    ...(sel.type === "shot" ? [pictureItem(cur.item)] : []),
    { label: "以片段設定區域", icon: "range-x", hint: keyLabel("edit.rangeFromClip"), onClick: run(rangeFromClip) },
    { divider: true },
    { label: `刪除${count}`, icon: "trash", danger: true, hint: keyLabel("edit.delete"), onClick: () => deleteSelection(data().project, sel) },
    { label: `漣漪刪除${count}`, icon: "trash", danger: true, hint: keyLabel("edit.rippleDelete"),
      onClick: () => rippleDelete(data().project, sel), disabled: sel.type !== "shot" && !rippleOps(project, sel) },
    ...(sel.type === "shot" ? colorItems(cur.item) : []),
    ...(sel.type === "audio" ? audioColorItems(group) : []),
  ];
}

// The menu of a set of several kinds: what can be done to all of it.
function mixItems(data, sel, items) {
  const run = (fn) => () => fn(data().project, data().clips, sel);
  const allOff = !items.some(({ type, item }) => !item[OFF_FIELD[type]]);
  const count = `（${items.length} 個）`;
  return [
    { header: countText(items) },
    { label: `複製${count}`, icon: "copy", hint: keyLabel("edit.copy"), onClick: run(copyItem),
      title: "移動播放頭後貼上，彼此的時間差與所在軌道不變，也能貼到另一個專案" },
    { label: "在播放頭貼上", icon: "clipboard", hint: keyLabel("edit.paste"), onClick: () => pasteItem(data().project, data().clips) },
    { divider: true },
    { label: `${allOff ? "啟用片段" : "停用片段"}${count}`, icon: allOff ? "eye" : "eye-off", hint: keyLabel("edit.toggleEnabled"),
      onClick: run(toggleEnabled) },
    { divider: true },
    { label: `刪除${count}`, icon: "trash", danger: true, hint: keyLabel("edit.delete"), onClick: () => deleteSelection(data().project, sel) },
    { label: `漣漪刪除${count}`, icon: "trash", danger: true, hint: keyLabel("edit.rippleDelete"),
      onClick: () => rippleDelete(data().project, sel) },
  ];
}

// onContextMenu on the timeline canvas. data(): the project and sequence as they are now, so an item picked
// after the project changed acts on the current one.
export function timelineMenu(e, data) {
  if (e.defaultPrevented || e.target.closest("input, textarea, [contenteditable]")) return;
  e.preventDefault();
  const el = e.target.closest("[data-sel]");
  if (!el) return;
  const [type, id] = el.dataset.sel.split(":");
  const sel = { type, id };
  const { project, clips } = data();
  const cur = NAMES[type] && current(project, clips, sel);
  if (!cur) return;
  const mix = multiMix(getState());
  if (mix && inMix(mix, type, id)) { // the menu acts on the whole set
    setState(selectItems(mix.items, sel));
    openMenu(e, mixItems(data, sel, selectedWith(project, sel)));
    return;
  }
  const now = getState().editSel;
  if (!now || now.type !== type || now.id !== id) {
    // a set picked before something else was selected stays gone: right-clicking one of its clips takes that one
    const live = [...(multiAudio(getState()) || []), ...(multiClip(getState()) || [])];
    setState(live.includes(id) ? { editSel: sel } : { editSel: sel, audioSel: null, clipSel: null });
  }
  // A right-click inside a Shift or Ctrl selection keeps it, so the menu acts on all of it.
  if (type === "shot" && getState().selected.length > 1 && getState().selected.includes(id)) setState({ focus: id, inspectorTab: "edit" });
  else if (type === "shot") focusShot(id, { tab: "edit" });
  openMenu(e, clipItems(data, sel, cur));
}
