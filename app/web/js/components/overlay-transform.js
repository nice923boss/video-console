// An upper-track clip's opacity, move, scale, rotation and crop in the shot's own 複合、變換、裁剪 sections
// (TransformFields in transform-panel.js), so both are edited the same way. The clip is stored as a box: x, y of
// its top-left corner and w as fractions of the frame, crop as fractions of its own picture (app/vc/overlayshape.py).
// Here that box reads as a shot transform: position is the box centre from the frame centre (right and up
// positive), scale 100% is the whole picture fitted to the frame (as a new clip lands, fitFrame), and crop is in
// the pixels of that fitted picture. Keyframed fields change their key at the playhead (keyedPatch); a section's
// reset also drops its fields' keys. While a slider is dragged the change lives in the store's overlayDraft so the
// preview follows (player-engine.js), and letting go saves it as one undo step.
import { html, useEffect } from "../lib/h.js";
import { getState, setState, useStore } from "../lib/store.js";
import { ops, whenSaved } from "../lib/actions.js";
import { clock } from "../lib/clock.js";
import { clamp, round } from "../lib/format.js";
import { fillFrame, fitFrame, overlayHeight } from "../lib/sequence.js";
import { hasKeys, valueAt } from "../lib/keyframes.js";
import { CROP_MAX, SIDES, fullTransform } from "../lib/transform.js";
import { keyedPatch } from "./key-panel.js";
import { TransformFields } from "./transform-panel.js";
import { Button } from "./ui.js";

const PARTS = { opacity: ["opacity"], move: ["x", "y", "w", "rotation"], crop: ["crop"] };
const off = (a, b) => Math.abs(a - b) > 1e-6;

// Keyframes left once `fields` go from every key.
const keysWithout = (item, fields) => (item.keyframes || [])
  .map((k) => Object.fromEntries(Object.entries(k).filter(([f]) => !fields.includes(f))))
  .filter((k) => Object.keys(k).some((f) => f !== "t"));

export function OverlayTransform({ project, item, media, local }) {
  const draft = useStore((s) => s.overlayDraft);
  const W = Number(project.settings.width) || 1920;
  const H = Number(project.settings.height) || 1080;
  const start = Number(item.start || 0);
  const len = Number(item.length || 0);
  const mine = draft && draft.id === item.id ? draft : null;
  const shown = mine ? { ...item, ...mine.patch } : item;
  const fit = fitFrame(media, W, H);
  const fitW = fit.w;
  const fitH = overlayHeight({ w: fitW }, media, W, H);
  const heightOf = (w) => overlayHeight({ w }, media, W, H);

  // A panel closed mid-drag must not leave its draft on the preview.
  useEffect(() => () => {
    const d = getState().overlayDraft;
    if (d && d.id === item.id) setState({ overlayDraft: null });
  }, [item.id]);

  // The clip's box read as a shot transform, at the playhead.
  const transformOf = (src) => {
    const at = (f, fallback) => Number(valueAt(src, f, local, fallback));
    const w = at("w", 0.35);
    const c = { l: 0, r: 0, t: 0, b: 0, ...(src.crop || {}) };
    return {
      ...fullTransform(null),
      opacity: at("opacity", 1),
      x: at("x", 0) + w / 2 - 0.5,
      y: 0.5 - (at("y", 0) + heightOf(w) / 2),
      rotation: at("rotation", 0),
      scale: w / fitW,
      crop: { l: c.l * fitW, r: c.r * fitW, t: c.t * fitH, b: c.b * fitH },
    };
  };
  const t = transformOf(shown); // what the fields show, a dragged slider's draft included
  const base = mine ? transformOf(item) : t; // what is saved
  const bw = Number(valueAt(shown, "w", local, 0.35));
  const bh = heightOf(bw);
  const savedW = Number(valueAt(item, "w", local, 0.35));

  // The clip fields that change from the saved clip to next. Compared with the saved clip, not the draft: letting
  // go of a slider commits the value its draft already shows, and against the draft that would read as no change.
  const toValues = (next) => {
    const v = {};
    if (off(next.opacity, base.opacity)) v.opacity = round(clamp(next.opacity, 0, 1), 2);
    const scaled = off(next.scale, base.scale);
    const w = scaled ? clamp(next.scale * fitW, 0.05, 4) : savedW;
    if (scaled) v.w = round(w, 4);
    if (scaled || off(next.x, base.x)) v.x = round(clamp(0.5 + next.x - w / 2, -4, 4), 4);
    if (scaled || off(next.y, base.y)) v.y = round(clamp(0.5 - next.y - heightOf(w) / 2, -4, 4), 4);
    if (off(next.rotation, base.rotation)) v.rotation = round(clamp(next.rotation, -3600, 3600), 1);
    if (SIDES.some((k) => off(next.crop[k], base.crop[k]))) {
      const own = Object.fromEntries(SIDES.map((k) => [k, round(next.crop[k] / (k === "l" || k === "r" ? fitW : fitH), 4)]));
      for (const [k, o] of [["l", "r"], ["t", "b"]]) own[k] = Math.min(own[k], round(CROP_MAX - own[o], 4));
      v.crop = SIDES.some((k) => own[k] > 0) ? own : null;
    }
    return v;
  };
  const here = () => clamp(clock.time - start, 0, len);
  const patchOf = (next) => {
    const v = toValues(next);
    return Object.keys(v).length ? keyedPatch(item, here(), v) : null;
  };
  const save = (patch, label, coalesce = null) => {
    if (!patch) {
      setState({ overlayDraft: null });
      return;
    }
    const pending = { id: item.id, patch };
    setState({ overlayDraft: pending });
    ops([{ op: "overlay.update", id: item.id, patch }], { label, coalesce }).then(whenSaved).then(() => {
      if (getState().overlayDraft === pending) setState({ overlayDraft: null });
    });
  };
  const preview = (next) => {
    const patch = patchOf(next);
    setState({ overlayDraft: patch ? { id: item.id, patch } : null });
  };
  const commit = (next, label, coalesce = null) => save(patchOf(next), label, coalesce);
  const keysOn = (fields) => fields.some((f) => hasKeys(item, f));
  // A reset lands plain values and drops the section's keyframes, in one step.
  const reset = (next, label, part) => {
    const fields = PARTS[part] || [];
    const plain = { opacity: { opacity: 1 }, move: { ...fit, rotation: 0 }, crop: { crop: null } }[part] || {};
    save({ ...plain, ...(keysOn(fields) ? { keyframes: keysWithout(item, fields) } : {}) }, label);
  };

  // Place buttons: the whole picture fitted or filling the frame, or the clip as it is put in a corner or the middle.
  const mx = 0.03;
  const my = (0.03 * W) / H;
  const spots = [
    { label: "滿版", ...fit },
    { label: "填滿", ...fillFrame(media, W, H) },
    { label: "左上", x: mx, y: my },
    { label: "右上", x: 1 - bw - mx, y: my },
    { label: "置中", x: (1 - bw) / 2, y: (1 - bh) / 2 },
    { label: "左下", x: mx, y: 1 - bh - my },
    { label: "右下", x: 1 - bw - mx, y: 1 - bh - my },
  ];
  const place = ({ x, y, w }) => save(keyedPatch(item, here(),
    { x: round(clamp(x, -4, 4), 4), y: round(clamp(y, -4, 4), 4), ...(w ? { w } : {}) }), "片段位置");
  const top = html`<div class="row">
    ${spots.map((s) => html`<${Button} size="sm" kind="ghost" onClick=${() => place(s)}>${s.label}<//>`)}
  </div>`;

  const fullNote = item.full ? "滿版開著：播放時整張素材放滿畫框，這裡的位置、縮放、旋轉與裁剪先保留不用。" : "";
  const keyNote = (item.keyframes || []).length
    ? "有關鍵幀的項目改寫播放頭位置的關鍵幀，開啟整組平移則全部一起移動；重設會清掉那一區的關鍵幀。" : "";
  return html`<${TransformFields} t=${t} W=${W} H=${H} preview=${preview} commit=${commit} reset=${reset}
    keyBase=${`${item.id}:overlay`} simple cropW=${fitW * W} cropH=${fitH * H} top=${top}
    keyed=${{ opacity: keysOn(PARTS.opacity), move: keysOn(PARTS.move) }}
    notes=${{
      moveReset: "位置、旋轉、縮放回到剛放上來的樣子（整張素材放滿畫框置中）",
      move: `${fullNote}位置是片段中心離畫面中央的距離，往右、往上為正；縮放 100% 是整張素材放滿畫框，超出畫面的部分被裁掉；旋轉逆時針為正，繞著裁剪後畫面的中心。${keyNote}`,
      crop: "從片段自己的畫面四邊切掉，切掉的部分變透明、看得到下層；位置與縮放仍以裁剪前的整張計算。",
    }} />`;
}
