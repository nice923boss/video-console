// 自動防抖: measure each clip's handheld shake over the part it plays (app/vc/shake.py), show the readings,
// and on 套用 stabilize those at or past the threshold that stay ticked, in one undo step. A shot that pans or
// follows someone too much to stabilize within the zoom limit ("pan") is left alone; one stabilized before is
// ticked too, and 套用 switches it back to the footage.
import { html, useState } from "../lib/h.js";
import { getState } from "../lib/store.js";
import { autoStabilizeReq } from "../lib/actions.js";
import { buildSequence, videoTake } from "../lib/sequence.js";
import { multiClip } from "./tl-clip-sel.js";
import { shotLabel, fmtTime } from "../lib/format.js";
import { upsertJobs } from "../lib/jobs-actions.js";
import { useDialogKeys } from "../lib/keymap.js";
import { openModal, Modal } from "./overlay.js";
import { Button, Badge } from "./ui.js";
import { toast, dismissToast, toastError } from "./toast.js";

const DECISIONS = {
  stabilize: { text: "要防抖", tone: "warn" },
  done: { text: "已防抖", tone: "ok" },
  steady: { text: "不晃", tone: "neutral" },
  short: { text: "太短", tone: "neutral" },
  nogyro: { text: "缺陀螺儀", tone: "danger" },
  pan: { text: "搖鏡不防抖", tone: "neutral" },
};
const ORDER = ["stabilize", "done", "pan", "steady", "short", "nogyro"];
const rowKey = (r) => `${r.overlay ? "o" : "s"}${r.id}`;
// Rows 套用 changes: stabilize, or switch an earlier copy of a "pan" shot back to the footage.
const acts = (r) => r.decision === "stabilize" || (r.decision === "pan" && r.stabilized);
const zoomText = (r) => (r.zoom == null ? "" : `放大 ${Math.round(r.zoom)}%`);

// Each report row with its timeline time and a readable name, in timeline order.
function placed(project, rows) {
  const starts = new Map(buildSequence(project, true).map((c) => [c.shot.id, c.start]));
  const overlays = new Map((project.overlays || []).map((o) => [o.id, o]));
  return rows.map((r) => {
    if (r.overlay) {
      const o = overlays.get(r.id) || {};
      const item = (project.media || {})[o.mediaId] || {};
      return { ...r, at: Number(o.start) || 0, label: (o.name || item.name || "上層片段").trim() };
    }
    const i = project.shots.findIndex((s) => s.id === r.id);
    return { ...r, at: starts.get(r.id) ?? 0, label: i >= 0 ? shotLabel(project.shots[i], i) : r.name || r.id };
  }).sort((a, b) => a.at - b.at || (a.overlay ? 1 : 0) - (b.overlay ? 1 : 0));
}

// Closes with {ids, overlays}: the shots and upper-track clips still ticked among those to stabilize.
function Report({ rows, close }) {
  const todo = rows.filter(acts);
  const [skip, setSkip] = useState(() => new Set());
  const chosen = todo.filter((r) => !skip.has(rowKey(r)));
  const counts = ORDER.map((d) => [d, rows.filter((r) => r.decision === d).length]).filter(([, n]) => n);
  const threshold = rows.length ? rows[0].threshold : 0.3;
  const maxZoom = rows.length ? rows[0].maxZoom ?? 10 : 10;
  const undo = chosen.filter((r) => r.decision === "pan").length;
  const applyText = [chosen.length - undo && `${chosen.length - undo} 段防抖`, undo && `${undo} 段取消防抖`]
    .filter(Boolean).join("、");
  const apply = () => chosen.length && close({
    ids: chosen.filter((r) => !r.overlay).map((r) => r.id),
    overlays: chosen.filter((r) => r.overlay).map((r) => r.id),
  });
  const tick = (r, on) => setSkip((prev) => {
    const next = new Set(prev);
    if (on) next.delete(rowKey(r)); else next.add(rowKey(r));
    return next;
  });
  useDialogKeys({ "dialog.confirm": { fn: apply } });
  return html`<${Modal} title="自動防抖：晃動量測結果" width=${720} onClose=${() => close(false)}
      footer=${html`
        <${Button} onClick=${() => close(false)}>${todo.length ? "取消" : "關閉"}<//>
        <${Button} kind="primary" icon="camera" disabled=${!chosen.length} onClick=${apply}>
          ${chosen.length ? `套用：${applyText}` : todo.length ? "沒有勾選要防抖的片段" : "沒有要防抖的片段"}<//>`}>
    <p class="modal-text">量了 ${rows.length} 段，每段只量時間軸上實際播放的範圍。晃動是畫面跟著手抖的幅度（扣掉平移、推軌這類刻意的運鏡），以畫面寬度的百分比表示；達 ${threshold.toFixed(2)}% 才防抖。防抖會整段放大來裁掉晃動的黑邊，鏡頭在搖或跟拍時放大得多：先降低平滑度，放大仍超過 ${maxZoom}% 就不防抖（搖鏡不防抖）。${todo.length ? "晃動是刻意的（片頭動畫、追拍）就取消勾選，那段不防抖。" : ""}</p>
    <div class="autostab-counts">
      ${counts.map(([d, n]) => html`<${Badge} key=${d} tone=${DECISIONS[d].tone}>${DECISIONS[d].text} ${n}<//>`)}
    </div>
    <ol class="autostab-list">
      ${rows.map((r) => {
        const hot = acts(r);
        const off = hot && skip.has(rowKey(r));
        const time = fmtTime(r.at, { tenths: false });
        return html`<li key=${rowKey(r)} class=${off ? "off" : hot ? "hot" : ""}>
          ${hot ? html`<label class="autostab-time" title=${r.decision === "pan" ? "取消勾選：保留現有防抖" : "取消勾選：這段不防抖"}>
              <input type="checkbox" checked=${!off} onChange=${(e) => tick(r, e.currentTarget.checked)} />${time}</label>`
            : html`<span class="autostab-time">${time}</span>`}
          <span class="autostab-name" title=${r.label}>${r.label}${r.overlay && html` <${Badge} tone="blue">上層<//>`}</span>
          <span class="autostab-jitter" title=${zoomText(r) && `防抖${r.decision === "pan" ? "最少要" : r.decision === "done" ? "現有" : "預估"}${zoomText(r)}`}>${r.frames >= 8 ? `${Number(r.jitter).toFixed(2)}%` : ""}</span>
          <${Badge} tone=${off ? "neutral" : (DECISIONS[r.decision] || DECISIONS.short).tone}>${off ? "略過" : (DECISIONS[r.decision] || { text: r.decision }).text}<//>
          <span class="autostab-reason">${r.reason}</span>
        </li>`;
      })}
    </ol>
  <//>`;
}

// What the command measures: the selected video shots, else the selected upper-track camera clips, else the whole
// project ({}). null when the selection holds no video.
export function autoStabTarget(sel) {
  const s = getState();
  const project = s.project;
  if (!project || !sel) return {};
  if (sel.type === "shot") {
    const ids = s.selected.length > 1 && s.selected.includes(sel.id) ? s.selected : [sel.id];
    const shots = project.shots.filter((x) => ids.includes(x.id) && videoTake(project, x));
    return shots.length ? { ids: shots.map((x) => x.id) } : null;
  }
  if (sel.type === "overlay") {
    const ids = multiClip(s) || [sel.id];
    const camera = (o) => { const m = (project.media || {})[o.mediaId]; return m && m.kind === "video" && !m.alphaCodec; };
    const clips = (project.overlays || []).filter((o) => ids.includes(o.id) && camera(o));
    return clips.length ? { overlays: clips.map((o) => o.id) } : null;
  }
  return {};
}

// body: {ids} for chosen shots, {overlays} for chosen upper-track clips, {} for the whole project.
export async function autoStabilize(body = {}) {
  if (!body) {
    toast("選取的片段沒有攝影機影片，無法量晃動", { level: "warn" });
    return;
  }
  const busy = toast("正在量測晃動（每段只量用到的範圍，量過的不再重量）…", { duration: 0, progress: null });
  let res;
  try {
    res = await autoStabilizeReq({ ...body, dryRun: true });
  } catch (err) {
    dismissToast(busy);
    toastError(err, "無法量測晃動");
    return;
  }
  dismissToast(busy);
  if (!res) return;
  const project = getState().project;
  if (!project) return;
  const pick = await openModal((close) => html`<${Report} rows=${placed(project, res.shots || [])} close=${close} />`);
  if (!pick) return;
  let done;
  try {
    done = await autoStabilizeReq({ ...body, ...pick });
  } catch (err) {
    toastError(err, "自動防抖沒有完成");
    return;
  }
  if (!done) return;
  const jobs = done.jobs || [];
  upsertJobs(jobs);
  const n = (done.shots || []).filter((r) => r.decision === "stabilize").length;
  const back = (done.shots || []).filter((r) => r.decision === "pan" && r.stabilized).length;
  toast(`${done.label || "自動防抖"}：${n} 段防抖${back ? `、${back} 段取消防抖` : ""}${jobs.length ? `，${jobs.length} 個在背景處理` : ""}`,
    { duration: 3000 });
}
