// Blur, mosaic, picture and text boxes over a shot's picture, to hide a face or a logo or to stick an icon or a
// word on something (GR-12). Each box is placed with
// sliders as a share of the output frame; while one is dragged the list lives in the store's maskDraft, so the
// preview follows, and letting go saves it as one undo step (as GradeEditor does for grades). On a video shot a
// box can be tracked (masktrack.py): the server follows what it covers from the playhead frame and stores the
// path on the mask, which the preview and the export then move the box along. A picture box shows a library
// picture (uploaded here if need be), a text box a word, both drawn by the server (maskstickers.py). An erase box
// on a video shot is taken out of every frame by an "erase" job (erase.py), which makes a version labelled 擦除.
import { html, useEffect, useRef, useState } from "../lib/h.js";
import { getState, setState, useStore } from "../lib/store.js";
import { editCmd, loadProject, updateShot, whenSaved } from "../lib/actions.js";
import { api } from "../lib/api.js";
import { clock } from "../lib/clock.js";
import { DEFAULT_MASK, MAX_MASKS, eraseBaked, eraseMasks, isErase } from "../lib/masks.js";
import { videoTake } from "../lib/sequence.js";
import { showQueued, uploadFiles } from "../lib/jobs-actions.js";
import { loadFonts } from "../dialogs/caption-style-dialog.js";
import { toast, toastError } from "./toast.js";
import { Badge, Button, Field, IconButton, Segmented, Select, Slider, TextInput } from "./ui.js";

const MODES = [
  { value: "blur", label: "模糊" },
  { value: "mosaic", label: "馬賽克" },
  { value: "image", label: "圖片" },
  { value: "text", label: "文字" },
  { value: "erase", label: "擦除" },
];
const STILL_MODES = MODES.filter((o) => o.value !== "erase");
const STRENGTH = { blur: "模糊強度", mosaic: "格子大小", image: "不透明度", text: "不透明度" };
const IMAGE_TYPES = "image/png,image/jpeg,image/webp,image/gif,image/bmp";

function useFontList() {
  const [list, setList] = useState([]);
  useEffect(() => {
    let live = true;
    loadFonts().then((l) => live && setList(l), () => {});
    return () => { live = false; };
  }, []);
  return list;
}
const pct = (v) => `${Math.round(v * 100)}%`;
const round3 = (v) => Math.round(v * 1000) / 1000;

// The box kept inside the frame after one value changed, as opfields.py _masks keeps it.
function withValue(m, k, v) {
  const next = { ...m, [k]: round3(v) };
  return { ...next, x: Math.min(next.x, round3(1 - next.w)), y: Math.min(next.y, round3(1 - next.h)) };
}

// Track (or clear the path of) mask i of a video shot from clip time t, then load the stored result.
async function trackMask(shot, i, t, clear) {
  const { pid } = getState();
  const res = await api.post(`/api/projects/${pid}/shots/${shot.id}/masks/${i}/track`, clear ? { clear: true } : { t });
  await loadProject(pid);
  if (clear) return;
  const lost = res.lost ? `，${res.lost} 格對不上（框停在上一格的位置）` : "";
  toast(`遮罩 ${i + 1} 已追蹤 ${res.frames} 格，路徑 ${res.points} 點${lost}`, { level: res.lost ? "warn" : "info", duration: 5000 });
}

// on true: play a copy with the current erase boxes taken out (rendered in the background if none fits); false: back.
function eraseShot(shot, on) {
  editCmd({ cmd: "erase", id: shot.id, on }).then((res) => {
    if (!res) return;
    if (res.job) showQueued(res.job);
    else toast(res.label, { id: "erase", duration: 2000 });
  });
}

// The erase state of a video shot under its boxes: a job under way, the copy it plays, and the buttons.
function EraseBar({ project, shot, vid, jobs, draft }) {
  const job = jobs.find((j) => j.pid === project.id && j.kind === "erase" && j.shotId === shot.id
    && (j.status === "queued" || j.status === "running"));
  const has = eraseMasks(shot.masks).length > 0;
  const copy = isErase(vid);
  const baked = eraseBaked(project, shot, vid);
  const status = job ? (job.status === "running" ? `擦除中 ${Math.round((job.progress || 0) * 100)}%` : "擦除排隊中")
    : baked ? "" : copy ? "擦除框改過了，重新擦除後才會套用新的框" : "預覽的虛線框還沒擦除；按「擦除」逐格補上框內畫面";
  return html`<div class="mask-card">
    <div class="mask-track">
      <span class="mask-name">擦除</span>
      ${baked && html`<${Badge} tone="blue" title="鏡頭正在播放擦除後的版本">已擦除<//>`}
      ${!baked && html`<${Button} size="sm" icon="sparkles" busy=${!!job} disabled=${!!job || !has || !!draft}
        title="用 AI 逐格補上擦除框裡的畫面，產生一個「擦除」版本（剪輯範圍前後各多留 0.5 秒）"
        onClick=${() => eraseShot(shot, true)}>${copy ? "重新擦除" : "擦除"}<//>`}
      ${copy && html`<${Button} size="sm" kind="ghost" disabled=${!!job} title="換回擦除前的原始影片"
        onClick=${() => eraseShot(shot, false)}>取消擦除<//>`}
    </div>
    ${status && html`<p class="insp-hint"><span>${status}</span></p>`}
  </div>`;
}

export function MaskEditor({ shot, clip }) {
  const draft = useStore((s) => s.maskDraft);
  const project = useStore((s) => s.project);
  const media = (project && project.media) || {};
  const jobs = useStore((s) => s.jobs);
  const fonts = useFontList();
  const [busy, setBusy] = useState(-1);
  const [waiting, setWaiting] = useState(null); // { job, index }: an uploaded picture going into box `index`
  const fileInput = useRef(null);
  const uploadFor = useRef(-1);
  const saved = shot.masks || [];
  const masks = draft && draft.id === shot.id ? draft.masks : saved;

  // A panel closed mid-drag must not leave its draft on the preview.
  useEffect(() => () => {
    const d = getState().maskDraft;
    if (d && d.id === shot.id) setState({ maskDraft: null });
  }, [shot.id]);

  const preview = (next) => setState({ maskDraft: { id: shot.id, masks: next } });
  // The draft stays on until the saved project lands, so the preview does not blink back to the old boxes.
  const commit = (next, label = "調整遮罩") => {
    if (JSON.stringify(next) === JSON.stringify(saved)) {
      setState({ maskDraft: null });
      return;
    }
    const mine = { id: shot.id, masks: next };
    setState({ maskDraft: mine });
    updateShot(shot.id, { masks: next }, { label }).then(whenSaved).then(() => {
      if (getState().maskDraft === mine) setState({ maskDraft: null });
    });
  };
  const change = (i, k, v) => masks.map((m, j) => (j === i ? withValue(m, k, v) : m));
  const set = (i, patch, label) => commit(masks.map((m, j) => (j === i ? { ...m, ...patch } : m)), label);
  const pictures = Object.values(media).filter((m) => m.kind === "image")
    .map((m) => ({ value: m.id, label: m.name || m.id }));
  const fontOptions = fonts.map((f) => ({ value: f.name, label: f.label }));

  // An uploaded picture goes into its box once its import job is done and the project shows the new item.
  useEffect(() => {
    if (!waiting) return;
    const job = jobs.find((j) => j.id === waiting.job);
    if (!job || job.status === "queued" || job.status === "running") return;
    setWaiting(null);
    const mid = job.status === "done" && job.result && (job.result.mediaIds || [])[0];
    if (!mid) {
      toast("圖片匯入失敗，請再試一次", { level: "warn" });
      return;
    }
    if (waiting.index < masks.length) set(waiting.index, { media: mid }, "遮罩圖片");
  }, [waiting, jobs]);
  const pick = (i) => {
    uploadFor.current = i;
    if (fileInput.current) fileInput.current.click();
  };
  const upload = async (e) => {
    const file = e.currentTarget.files && e.currentTarget.files[0];
    e.currentTarget.value = "";
    if (!file) return;
    const [job] = await uploadFiles([file], { target: "library" });
    if (job) setWaiting({ job: job.id, index: uploadFor.current });
  };
  const canTrack = !!clip && clip.source === "video";
  // Erasing works on the shot's video take, whether or not it is in the sequence.
  const vid = project && videoTake(project, shot);
  const modes = (m) => (vid || m.mode === "erase" ? MODES : STILL_MODES);
  // From the playhead frame while it is on this clip, else the clip's middle.
  const track = async (i, clear = false) => {
    const t = clock.time - clip.start;
    setBusy(i);
    try {
      await trackMask(shot, i, t >= 0 && t < clip.length ? t : clip.length / 2, clear);
    } catch (err) {
      toastError(err, clear ? "清除追蹤" : "遮罩追蹤");
    } finally {
      setBusy(-1);
    }
  };

  const slider = (i, k, label, min, max) => html`<${Field} label=${label}>
    <${Slider} value=${masks[i][k]} min=${min} max=${max} step=${0.005} format=${pct}
      onChange=${(v) => preview(change(i, k, v))} onCommit=${(v) => commit(change(i, k, v))} />
  <//>`;

  return html`<div class="mask-list">
    ${masks.map((m, i) => html`<div class="mask-card" key=${i}>
      <div class="mask-head">
        <span class="mask-name">遮罩 ${i + 1}</span>
        <${IconButton} icon="trash" size=${14} title="刪除這個遮罩"
          onClick=${() => commit(masks.filter((_, j) => j !== i), "刪除遮罩")} />
      </div>
      <${Segmented} size="sm" value=${m.mode} options=${modes(m)}
        onChange=${(mode) => commit(masks.map((x, j) => (j === i ? { ...x, mode } : x)))} />
      ${m.mode === "image" && html`<${Field} label="圖片">
        <div class="mask-pick">
          <${Select} value=${m.media || null} options=${pictures} placeholder=${pictures.length ? "選一張素材庫的圖片" : "素材庫還沒有圖片"}
            onChange=${(mid) => set(i, { media: mid }, "遮罩圖片")} />
          <${Button} size="sm" icon="upload" disabled=${!!waiting} title="上傳圖示或圖片（放進素材庫）"
            onClick=${() => pick(i)}>${waiting && waiting.index === i ? "匯入中…" : "上傳圖片"}<//>
        </div>
      <//>`}
      ${m.mode === "text" && html`<${Field} label="文字">
        <${TextInput} value=${m.text || ""} placeholder="輸入要顯示的文字" maxLength=${200}
          onChange=${(text) => preview(masks.map((x, j) => (j === i ? { ...x, text } : x)))}
          onBlur=${(e) => set(i, { text: e.currentTarget.value }, "遮罩文字")} />
      <//>
      <div class="mask-pick">
        <${Select} value=${m.font || null} options=${fontOptions} placeholder="預設字型（微軟正黑體）" title="字型"
          onChange=${(font) => set(i, { font }, "遮罩字型")} />
        <input type="color" class="mask-color" title="文字顏色" value=${m.color || "#ffffff"}
          onChange=${(e) => set(i, { color: e.currentTarget.value }, "遮罩文字顏色")} />
      </div>`}
      <div class="row-2">${slider(i, "x", "水平位置", 0, 1 - m.w)}${slider(i, "y", "垂直位置", 0, 1 - m.h)}</div>
      <div class="row-2">${slider(i, "w", "寬度", 0.02, 1)}${slider(i, "h", "高度", 0.02, 1)}</div>
      ${m.mode !== "erase" && slider(i, "strength", STRENGTH[m.mode] || "模糊強度", 0.1, 1)}
      ${canTrack && html`<div class="mask-track">
        <${Button} size="sm" icon="crosshair" disabled=${busy >= 0 || !!draft}
          title="把框對準要遮的東西，從播放頭這一格（不在這個鏡頭上時用中間那格）開始，讓框跟著它移動"
          onClick=${() => track(i)}>${busy === i ? "追蹤中…" : m.track && m.track.length ? "重新追蹤" : "追蹤移動"}<//>
        ${m.track && m.track.length > 0 && html`<${Badge} tone="blue" title="框會沿這條路徑移動；再拖位置滑桿，整條路徑一起平移">已追蹤 ${m.track.length} 點<//>
          <${Button} size="sm" kind="ghost" disabled=${busy >= 0} onClick=${() => track(i, true)}>清除追蹤<//>`}
      </div>`}
    </div>`)}
    ${vid && (eraseMasks(saved).length > 0 || isErase(vid))
      && html`<${EraseBar} project=${project} shot=${shot} vid=${vid} jobs=${jobs} draft=${draft && draft.id === shot.id} />`}
    <${Button} size="sm" icon="plus" disabled=${masks.length >= MAX_MASKS}
      title=${masks.length >= MAX_MASKS ? `每個鏡頭最多 ${MAX_MASKS} 個遮罩` : "在畫面中央加一個模糊框"}
      onClick=${() => commit([...masks, DEFAULT_MASK], "新增遮罩")}>新增遮罩<//>
    <input type="file" ref=${fileInput} accept=${IMAGE_TYPES} hidden onChange=${upload} />
  </div>`;
}
