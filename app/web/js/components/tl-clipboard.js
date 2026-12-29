// Copy and paste of timeline clips (edit.copy / edit.paste): shots, upper-track pictures, captions (with their
// voice-overs), adjustment layers and soundtrack clips. The copy lands at the playhead. And of a clip's settings
// (edit.copyAttrs / edit.pasteAttrs): a shot's picture and sound, an audio clip's sound, an upper-track clip's
// place and look. Several selected clips copy as one set (lib/paste-set.js). A clip copied in another project whose library items or takes this project lacks asks before
// copying them in (lib/paste-borrow.js).
import { html } from "../lib/h.js";
import { ops, LINK_PREF } from "../lib/actions.js";
import { readPref } from "../lib/prefs.js";
import { api } from "../lib/api.js";
import { openModal, Modal, confirmDialog } from "./overlay.js";
import { getState, setState } from "../lib/store.js";
import { clock } from "../lib/clock.js";
import { newId, round, fmtTime, fmtBytes, shotLabel } from "../lib/format.js";
import { clipIndexAt, audioMedia } from "../lib/sequence.js";
import { keyHint, keyLabel } from "../lib/keymap.js";
import { toast, dismissToast, toastError } from "./toast.js";
import { watchRefuses } from "../lib/watch.js";
import { NOTHING, clipRefs, missingRefs, withBorrowed, borrowOps, borrowParts } from "../lib/paste-borrow.js";
import { copySet, pasteSet } from "../lib/paste-set.js";
import { hasOwnSound } from "../lib/voice-stems.js";
import { current, together, selectedWith } from "./tl-commands.js";
import { selectItems, countText } from "./tl-mix-sel.js";
import { captionHome } from "../lib/caption-paste.js";
import { styleById } from "../lib/caption-style.js";
import { ownMedia } from "../lib/own-media.js";

const LISTS = { audio: "audio", overlay: "overlays", caption: "captions", adjust: "adjustments" };
const NAMES = { shot: "鏡頭", audio: "音訊片段", overlay: "上方畫面", caption: "字幕", adjust: "調整圖層" };
const warn = (text) => toast(text, { level: "warn" });
const clone = (x) => JSON.parse(JSON.stringify(x));

// { type, item, voices, track, style, cut, pid, refs }: the clip as it was when copied; a caption also keeps its row
// and style, so it can paste into another project, and refs the library items and takes it shows (pid's ids). A cut (edit.cut) only marks the clip (state.cutClip, drawn faded with a
// dashed edge); the first paste moves it to the playhead. Copying or cutting something else drops the mark, and the
// clip stays where it was. Several clips copied together: { set, cut: false, pid, refs }.
let copied = null;

const LIST = { shot: "shots", audio: "audio", overlay: "overlays", caption: "captions", adjust: "adjustments" };

const find = (project, type, id) => (project[LIST[type]] || []).find((x) => x.id === id);

// The marked clip while it is still on the timeline (of the project it was cut in: a duplicate holds the same ids).
function cutOriginal(project) {
  return copied && copied.cut && copied.pid === project.id ? find(project, copied.type, copied.item.id) : null;
}

// 「name」（time）of a clip for the notices.
function clipText(project, clips, type, item) {
  let name = item.name;
  let start = Number(item.start || 0);
  if (type === "shot") {
    const clip = clips.find((c) => c.shot.id === item.id);
    name = shotLabel(item, clip ? clip.index : project.shots.findIndex((s) => s.id === item.id));
    start = clip ? clip.start : 0;
  } else if (type === "caption") name = (item.text || "").trim().slice(0, 16) || "空白字幕";
  else if (!name) {
    const media = (project.media || {})[item.mediaId];
    name = (media && media.name) || NAMES[type];
  }
  return `${NAMES[type]}「${name}」（${fmtTime(start)}）`;
}

// Nothing selected: false lets the browser copy text as usual. Otherwise a notice tail: "" or what happened to a
// clip marked by an earlier cut.
export function copyItem(project, clips, sel, cut = false) {
  if (!sel) return false;
  const item = sel.type === "shot" ? project.shots.find((s) => s.id === sel.id)
    : (project[LISTS[sel.type]] || []).find((x) => x.id === sel.id);
  if (!item) return warn("找不到選取的片段");
  const many = cut ? [] : selectedWith(project, sel).map((x) => ({ type: x.type, id: x.item.id }));
  if (many.length > 1) return copyMany(project, clips, many);
  const caption = sel.type === "caption";
  const voices = caption ? (project.audio || []).filter((a) => a.captionId === item.id) : [];
  const track = caption && (project.captionTracks || []).find((t) => t.id === item.track) || null;
  const style = caption ? styleById(project, item.style) : null;
  const before = cutOriginal(project);
  const dropped = before && before.id !== item.id ? `；先前剪下的${clipText(project, clips, copied.type, before)}取消剪下，留在原位` : "";
  copied = { ...clone({ type: sel.type, item, voices, track, style, refs: clipRefs(project, sel.type, item, voices) }), cut,
    pid: project.id };
  setState({ cutClip: cut ? { type: sel.type, id: item.id } : null });
  if (!cut) toast(`已複製${NAMES[sel.type]}${dropped}`, { id: "tl-copy", duration: dropped ? 5000 : 1500 });
  return dropped;
}

function copyMany(project, clips, items) {
  const before = cutOriginal(project);
  const dropped = before ? `；先前剪下的${clipText(project, clips, copied.type, before)}取消剪下，留在原位` : "";
  const { refs, ...set } = copySet(project, clips, items);
  copied = { set, refs, cut: false, pid: project.id };
  setState({ cutClip: null });
  const paste = keyLabel("edit.paste");
  toast(`已複製 ${countText(items)}，把播放頭移到要放的位置${paste ? `按 ${paste} ` : ""}貼上，也可以先開啟另一個專案再貼${dropped}`,
    { id: "tl-copy", duration: 4000 });
  return dropped;
}

// Ctrl+X on the marked clip again: unmark it.
export function cutItem(project, clips, sel) {
  if (!sel) return false;
  const item = sel.type === "shot" ? project.shots.find((s) => s.id === sel.id) : find(project, sel.type, sel.id);
  if (!item) return warn("找不到選取的片段");
  if (selectedWith(project, sel).length > 1) {
    return warn("剪下一次只能一個片段。要移動整組，先複製、貼上，再刪除原本的");
  }
  const before = cutOriginal(project);
  if (before && before.id === item.id) {
    copied = { ...copied, cut: false };
    setState({ cutClip: null });
    return toast(`已取消剪下${clipText(project, clips, sel.type, item)}`, { id: "tl-copy", duration: 2500 });
  }
  const dropped = copyItem(project, clips, sel, true);
  if (dropped === false || dropped === undefined) return;
  toast(`已剪下${clipText(project, clips, sel.type, item)}，播放頭移到要放的位置按 ${keyLabel("edit.paste")} 貼上${dropped}`,
    { id: "tl-copy", duration: dropped ? 6000 : 3000 });
}

// The marked clip moves to the playhead, one undo step: a shot to after the shot under the playhead, others keep
// their track (an upper-track clip goes onto a new track above when its own is taken there).
function moveCut(project, clips, t, { type, item }, from) {
  const label = `移動${NAMES[type]}`;
  if (type === "shot") {
    const k = clipIndexAt(clips, t);
    let index = k >= 0 ? clips[k].index + 1 : project.shots.length;
    const i = project.shots.findIndex((s) => s.id === from.id);
    if (i < index) index -= 1;
    if (index === i) return toast("播放頭就在這個鏡頭的位置，沒有移動", { id: "tl-copy", duration: 2500 });
    return ops([{ op: "shot.move", id: from.id, index }], { label }).then(done("shot", from.id));
  }
  if (type === "caption") {
    const dt = t - Number(from.start);
    const list = [{ op: "caption.update", id: from.id, patch: { start: t, end: round(Number(from.end) + dt, 3) } }];
    for (const vo of (project.audio || []).filter((a) => a.captionId === from.id)) {
      list.push({ op: "audio.update", id: vo.id, patch: { start: Math.max(0, round(Number(vo.start) + dt, 3)) } });
    }
    return ops(list, { label }).then(done("caption", from.id));
  }
  if (type === "overlay") {
    const length = Number(from.length || 0);
    const busy = (project.overlays || []).some((o) => o.id !== from.id && o.layer === from.layer
      && o.start < t + length && t < o.start + Number(o.length || 0));
    const list = [];
    const patch = { start: t };
    if (busy) {
      patch.layer = newId("l");
      const layers = project.layers || [];
      const above = layers.findIndex((l) => l.id === from.layer);
      list.push({ op: "layer.add", layer: { id: patch.layer }, ...(above >= 0 ? { index: above + 1 } : {}) });
    }
    list.push({ op: "overlay.update", id: from.id, patch });
    return ops(list, { label }).then(done("overlay", from.id));
  }
  return ops([{ op: `${type}.update`, id: from.id, patch: { start: t } }], { label }).then(done(type, from.id));
}

const PASTE = { shot: pasteShot, audio: pasteAudio, overlay: pasteOverlay, caption: pasteCaption, adjust: pasteAdjust };

export function pasteItem(project, clips) {
  if (!copied) return warn(`還沒有複製片段，先選取片段再按${keyHint("edit.copy")}`);
  if (borrowing) return warn("正在複製素材到這個專案，等複製完再貼上");
  const t = round(clock.time, 3);
  const once = copied;
  const from = cutOriginal(project);
  copied = { ...copied, cut: false }; // pasting again makes copies
  setState({ cutClip: null });
  if (from) return moveCut(project, clips, t, once, from);
  const lack = once.pid && once.pid !== project.id ? missingRefs(project, once.refs) : null;
  if (lack) return pasteBorrowed(project, clips, t, once, lack);
  return paster(once)(project, clips, t, once);
}

const paster = (once) => (once.set ? pasteMany : PASTE[once.type]);

// The whole set in one undo step, selected afterwards. The notice tells what was added on the way.
async function pasteMany(project, clips, t, { set, pid }, got = NOTHING) {
  const link = readPref(LINK_PREF, true, (v) => typeof v === "boolean");
  const { list, items, notes, after } = pasteSet(project, set, t, { same: pid === project.id, got, link });
  if (!items.length) return warn(`沒有貼上：${notes.join("、")}`);
  const res = await ops(list, { label: `貼上 ${items.length} 個片段` });
  if (!res) return res;
  setState(selectItems(items));
  const where = after ? `，接在${shotLabel(after.shot, after.index)}後面` : "";
  toast(`已貼上 ${countText(items)}${where}${notes.length ? `；${notes.join("、")}` : ""}`,
    { id: "tl-copy", duration: notes.length ? 6000 : 3000 });
  return res;
}

// True while the files of a paste are being copied in: a second paste waits for it.
let borrowing = false;

const quoted = (names) => (names.length > 3 ? `${names.slice(0, 3).map((n) => `「${n}」`).join("、")}等 ${names.length} 個素材`
  : names.map((n) => `「${n}」`).join("、"));

// Asks, copies the files the clip shows into this project (POST /borrow, app/vc/borrow.py), then pastes: the
// records go in with the clip, one undo step. Undo takes the records out; the copied files stay until 清理.
async function pasteBorrowed(project, clips, t, once, lack) {
  if (watchRefuses()) return null;
  const path = `/api/projects/${encodeURIComponent(project.id)}/borrow`;
  const parts = borrowParts(lack);
  const info = { items: [], bytes: 0, from: "" };
  try {
    for (const part of parts) {
      const res = await api.post(path, { from: once.pid, ...part, check: true });
      info.items.push(...res.items);
      info.bytes += res.bytes;
      info.from = res.from;
    }
  } catch (err) {
    toastError(err, "沒辦法複製素材");
    return null;
  }
  const names = info.items.map((x) => x.name);
  const source = info.from ? `「${info.from}」專案` : "另一個專案";
  const ok = await confirmDialog({
    title: "素材不在這個專案",
    message: `複製的${once.set ? "片段" : NAMES[once.type]}用到${quoted(names)}，在${source}裡，這個專案沒有。`
      + `要把素材檔（${fmtBytes(info.bytes)}）複製到這個專案再貼上嗎？兩個專案各留一份，之後修改互不影響。`,
    confirmLabel: "複製並貼上",
  });
  if (!ok) return null;
  borrowing = true;
  toast("正在複製素材到這個專案…", { id: "tl-borrow", duration: 0 });
  const got = { media: [], takes: [] };
  try {
    for (const part of parts) {
      const res = await api.post(path, { from: once.pid, ...part });
      got.media.push(...res.media);
      got.takes.push(...res.takes);
    }
  } catch (err) {
    toastError(err, "素材沒有複製，片段沒有貼上");
    return null;
  } finally {
    borrowing = false;
    dismissToast("tl-borrow");
  }
  const now = getState().project;
  if (!now || now.id !== project.id) return warn("已切換到別的專案，片段沒有貼上；複製進去的素材檔可用「清理」移除");
  const res = await paster(once)(withBorrowed(now, got), clips, t, once, got);
  const count = got.media.length + got.takes.length;
  if (res && count && !once.set) {
    const cut = once.cut ? `；剪下的片段在${source}留在原位` : "";
    toast(`已從${source}複製 ${count} 個素材到這個專案並貼上${cut}`, { id: "tl-copy", duration: cut ? 5000 : 3000 });
  }
  return res;
}

const done = (type, id) => (res) => {
  if (res) setState({ editSel: { type, id } });
  return res;
};

// After the clip under the playhead. got: the records copied in from another project for it (pasteBorrowed).
function pasteShot(project, clips, t, { item }, got = NOTHING) {
  const { parked, ...rest } = item; // what the original holds stays with it
  const k = clipIndexAt(clips, t);
  const index = k >= 0 ? clips[k].index + 1 : project.shots.length;
  const shot = { ...rest, id: newId("s"), name: item.name ? `${item.name} 副本` : "" };
  return ops([...borrowOps(got, new Map([[item.id, shot.id]])), { op: "shot.add", shot, index }], { label: "貼上鏡頭" })
    .then(done("shot", shot.id));
}

// On the same track while it is free there, otherwise on a new track above it. A p5 or name card copy gets its own
// library item (lib/own-media.js); one copied in from another project already is its own.
function pasteOverlay(project, clips, t, { item }, got = NOTHING) {
  if (!project.media[item.mediaId]) return warn("複製的畫面素材不在這個專案裡");
  const layers = project.layers || [];
  const length = Number(item.length || 0);
  const busy = (project.overlays || []).some((o) => o.layer === item.layer && o.start < t + length && t < o.start + Number(o.length || 0));
  const list = [];
  let layer = item.layer;
  if (busy || !layers.some((l) => l.id === layer)) {
    layer = newId("l");
    const above = layers.findIndex((l) => l.id === item.layer);
    list.push({ op: "layer.add", layer: { id: layer }, ...(above >= 0 ? { index: above + 1 } : {}) });
  }
  const own = got.media.some((m) => m.id === item.mediaId) ? { mediaId: item.mediaId, ops: [] } : ownMedia(project, item.mediaId);
  const id = newId("o");
  list.push(...borrowOps(got), ...own.ops, { op: "overlay.add", item: { ...item, id, layer, mediaId: own.mediaId, start: t } });
  return ops(list, { label: "貼上上方畫面" }).then(done("overlay", id));
}

// "new", "same" or null (closed: no paste).
const askRow = ({ row, add }) => openModal((close) => html`<${Modal} title="這段時間已有字幕" width=${460}
    onClose=${() => close(null)}
    footer=${html`
      <button type="button" class="btn" onClick=${() => close(null)}>取消</button>
      <button type="button" class="btn" onClick=${() => close("same")}>貼在「${row}」</button>
      <button type="button" class="btn btn-primary" onClick=${() => close("new")}>新增軌道</button>`}>
    <p class="modal-text">「${row}」軌道在這段時間已有字幕。要多加一條「${add.track.name}」字幕軌道放這則字幕嗎？貼在「${row}」的話，重疊的字幕會上下錯開。</p>
  </${Modal}>`);

async function pasteCaption(project, clips, t, { item, voices, track, style }, got = NOTHING) {
  const { shot, ...rest } = item; // the shot's own caption stays one per shot
  const id = newId("c");
  const end = round(t + Number(item.end) - Number(item.start), 3);
  const home = captionHome(project, item, track, style, t, end);
  let row = home.track;
  const before = [...home.list];
  const notes = [...home.notes];
  if (home.busy) {
    const pick = await askRow(home.busy);
    if (!pick) return null;
    if (pick === "new") {
      before.unshift(home.busy.add);
      row = home.busy.add.track.id;
      notes.unshift(`新增字幕軌道「${home.busy.add.track.name}」`);
    }
  }
  const list = [...borrowOps(got), ...before, { op: "caption.add", item: { ...rest, id, start: t, end, track: row, style: home.style } }];
  for (const vo of voices.filter((a) => audioMedia(project, a))) {
    const start = round(t + Number(vo.start) - Number(item.start), 3);
    list.push({ op: "audio.add", item: { ...vo, id: newId("a"), captionId: id, start } });
  }
  return ops(list, { label: "貼上字幕" }).then(done("caption", id)).then((res) => {
    if (res && notes.length) toast(`已貼上字幕；${notes.join("、")}`, { id: "tl-copy", duration: 3500 });
    return res;
  });
}

function pasteAdjust(project, clips, t, { item }) {
  const id = newId("adj");
  return ops([{ op: "adjust.add", item: { ...item, id, start: t } }], { label: "貼上調整圖層" }).then(done("adjust", id));
}

// The copy starts at the playhead on a track of its own (a clip without `track` is its own track). It keeps its
// caption or shot only while no other clip holds that slot (copy, delete, paste puts it back); otherwise it would
// take the caption's voice or the shot's sound away from the original, so it pastes as a plain clip.
function pasteAudio(project, clips, t, { item }, got = NOTHING) {
  if (!audioMedia(project, item)) return warn("複製的音訊素材不在這個專案裡");
  const { captionId, shotId, track, ...rest } = item;
  const audio = project.audio || [];
  const bind = {};
  if (captionId && (project.captions || []).some((c) => c.id === captionId) && !audio.some((a) => a.captionId === captionId)) {
    bind.captionId = captionId;
  }
  if (shotId && project.shots.some((s) => s.id === shotId && s.audioDetached) && !audio.some((a) => a.shotId === shotId)) {
    bind.shotId = shotId;
  }
  const id = newId("a");
  return ops([...borrowOps(got), { op: "audio.add", item: { ...rest, ...bind, id, start: t } }], { label: "貼上音訊" }).then((res) => {
    if (!res) return res;
    setState({ editSel: { type: "audio", id } });
    if ((captionId && !bind.captionId) || (shotId && !bind.shotId)) {
      toast(`原片段還在，複本不綁定${captionId ? "字幕" : "鏡頭"}`, { id: "tl-copy", duration: 2500 });
    }
    return res;
  });
}

// ---- a clip's settings: a shot's picture (隱藏畫面, 不透明度, 變換, 裁剪, 變形, 調色, 遮罩, 綠幕去背 with its
// backdrop) and sound (volume, fades, 聲道, 降噪, 去回音, 壓縮器), an audio clip's sound, an upper-track clip's
// place and look (位置, 大小, 滿版 with its 縮小 and 底色, 不透明度, 裁剪, 旋轉, 調色, 去背, 音量)

// { look: {pictureHidden, transform, grade, masks, chroma, backdrop} | null, sound: {...} | null, pip: {...} | null }
let attrs = null;

// An upper-track clip's own settings; keyframes stay with their clip.
const PIP_ATTRS = ["x", "y", "w", "full", "fullFit", "fullBg", "opacity", "volume", "crop", "rotation", "grade"];

const volumeKeyed = (item) => (item.keyframes || []).some((k) => k.volume != null);

// Where a clip's sound settings are kept: {op, item, file, keyed} of an audio clip, or of a shot's own sound (of
// its audio clip while detached). Null for a clip without sound.
function soundOf(project, clips, type, item) {
  if (type === "shot" && item.audioDetached) {
    const audio = (project.audio || []).find((a) => a.shotId === item.id);
    return audio ? soundOf(project, clips, "audio", audio) : null;
  }
  if (type === "audio") {
    const media = audioMedia(project, item);
    return media ? { op: "audio.update", item, file: media.file, keyed: volumeKeyed(item) } : null;
  }
  const clip = type === "shot" && clips.find((c) => c.shot.id === item.id);
  return clip && hasOwnSound(clip) ? { op: "shot.update", item, file: clip.take.file, keyed: false } : null;
}

const lookOf = ({ pictureHidden, transform, grade, masks, chroma, backdrop }) => clone({ pictureHidden: !!pictureHidden,
  transform: transform || null, grade: grade || null, masks: masks || [], chroma: chroma || null, backdrop: backdrop || null });

const pipOf = (item) => clone({ ...Object.fromEntries(PIP_ATTRS.filter((k) => item[k] != null).map((k) => [k, item[k]])),
  chroma: item.chroma || null, keyed: (item.keyframes || []).length > 0 });

const soundAttrs = (src) => clone({ volume: src.keyed ? null : Number(src.item.volume ?? 1),
  fadeIn: Number(src.item.fadeIn || 0), fadeOut: Number(src.item.fadeOut || 0), channel: src.item.channel || null,
  denoise: src.item.denoise || null, dereverb: src.item.dereverb || null, comp: src.item.comp || null, file: src.file });

// The whole set replaces the target's: a key or effect the source lacks is switched off, its settings kept.
function lookPatch(look, to) {
  const patch = { pictureHidden: look.pictureHidden, transform: look.transform, grade: look.grade, masks: look.masks,
    backdrop: look.backdrop };
  if (look.chroma) patch.chroma = look.chroma;
  else if (to.chroma) patch.chroma = { ...to.chroma, on: false };
  return clone(patch);
}

// The noise sample is a stretch of the source's file, so it goes along only onto clips of that file.
function soundPatch(sound, to) {
  const patch = { fadeIn: sound.fadeIn, fadeOut: sound.fadeOut, channel: sound.channel };
  if (sound.volume != null && !to.keyed) patch.volume = sound.volume;
  for (const key of ["denoise", "dereverb", "comp"]) {
    if (sound[key]) patch[key] = key === "denoise" && to.file !== sound.file ? { ...sound.denoise, sample: null } : sound[key];
    else if (to.item[key]) patch[key] = { ...to.item[key], on: false };
  }
  return patch;
}

// {patch, unset}: what the source lacks goes back to its default on the target, a key it lacks switches off.
function pipOp(pip, to) {
  const patch = Object.fromEntries(PIP_ATTRS.filter((k) => pip[k] != null).map((k) => [k, pip[k]]));
  if (pip.chroma) patch.chroma = pip.chroma;
  else if (to.chroma) patch.chroma = { ...to.chroma, on: false };
  const unset = PIP_ATTRS.filter((k) => pip[k] == null && to[k] != null);
  return { op: "overlay.update", id: to.id, patch: clone(patch), ...(unset.length ? { unset } : {}) };
}

const what = (look, sound) => (look && sound ? "畫面與聲音屬性" : look ? "畫面屬性" : "聲音屬性");

function copyPip(item) {
  attrs = { look: null, sound: null, pip: pipOf(item) };
  toast(`已複製上方畫面屬性${attrs.pip.keyed ? "（關鍵幀不複製）" : ""}`, { id: "tl-copy", duration: 1500 });
}

function pastePip(project, sel, cur) {
  if (cur.type !== "overlay") return warn("複製的是上方畫面（投影片）屬性，只能貼到上方畫面");
  const targets = together(project, sel, cur.item);
  const keyed = targets.filter((x) => (x.keyframes || []).length).length;
  return ops(targets.map((to) => pipOp(attrs.pip, to)), { label: "貼上上方畫面屬性" }).then((res) => {
    if (!res) return res;
    const n = targets.length > 1 ? `到 ${targets.length} 個片段` : "";
    toast(`已貼上上方畫面屬性${n}${keyed ? `；${keyed} 段有關鍵幀，動畫照關鍵幀走` : ""}`,
      { id: "tl-copy", duration: keyed ? 5000 : 1500 });
    return res;
  });
}

// The selected shot or audio clip, else the shot under the playhead. Keyframes stay with their clip, so a volume
// set by keyframes is not copied.
export function copyAttrs(project, clips, sel) {
  const cur = current(project, clips, sel);
  if (cur && cur.type === "overlay") return copyPip(cur.item);
  if (!cur || (cur.type !== "shot" && cur.type !== "audio")) return warn("先選取鏡頭、音訊片段或上方畫面，再複製屬性");
  const src = soundOf(project, clips, cur.type, cur.item);
  const look = cur.type === "shot" ? lookOf(cur.item) : null;
  if (!look && !src) return warn("這段音訊找不到來源檔，沒有屬性可複製");
  attrs = { look, sound: src && soundAttrs(src), pip: null };
  toast(`已複製${what(look, src)}${src && src.keyed ? "（音量有關鍵幀，不含音量）" : ""}`, { id: "tl-copy", duration: 1500 });
}

// Onto every selected shot or audio clip, one undo step: the picture onto shots, the sound onto whatever has sound;
// an upper-track clip's onto upper-track clips.
export function pasteAttrs(project, clips, sel) {
  if (!attrs) return warn(`還沒有複製屬性，先選取鏡頭、音訊片段或上方畫面再按${keyHint("edit.copyAttrs")}`);
  const cur = current(project, clips, sel);
  if (attrs.pip) return cur ? pastePip(project, sel, cur) : warn("先選取要貼上的上方畫面");
  if (!cur || (cur.type !== "shot" && cur.type !== "audio")) return warn("屬性只能貼到鏡頭或音訊片段");
  const targets = together(project, sel, cur.item);
  const { look, sound } = attrs;
  const patches = new Map(); // "op id" -> {op, id, patch}: a shot's picture and its own sound share one update
  const add = (op, id, patch) => {
    const key = `${op} ${id}`;
    patches.set(key, { op, id, patch: { ...(patches.get(key)?.patch || {}), ...patch } });
  };
  let looked = 0;
  const sounds = [];
  for (const to of targets) {
    if (look && cur.type === "shot") {
      add("shot.update", to.id, lookPatch(look, to));
      looked += 1;
    }
    const dest = sound && soundOf(project, clips, cur.type, to);
    if (dest) {
      add(dest.op, dest.item.id, soundPatch(sound, dest));
      sounds.push(dest);
    }
  }
  if (!patches.size) {
    return warn(cur.type === "audio" ? "複製的是畫面屬性，只能貼到鏡頭" : "複製的是聲音屬性，只能貼到音訊片段或有原聲的鏡頭");
  }
  const other = sound && sound.denoise && sound.denoise.sample ? sounds.filter((to) => to.file !== sound.file).length : 0;
  const keyed = sound && sound.volume != null ? sounds.filter((to) => to.keyed).length : 0;
  const count = Math.max(looked, sounds.length);
  return ops([...patches.values()], { label: `貼上${what(looked, sounds.length)}` }).then((res) => {
    if (!res) return res;
    const notes = [other && `${other} 段的來源檔不同，降噪要重新取樣雜訊`, keyed && `${keyed} 段有音量關鍵幀，音量不變`].filter(Boolean);
    toast(`已貼上${what(looked, sounds.length)}${count > 1 ? `到 ${count} 個片段` : ""}${notes.length ? `；${notes.join("；")}` : ""}`,
      { id: "tl-copy", level: other ? "warn" : undefined, duration: notes.length ? 5000 : 1500 });
    return res;
  });
}
