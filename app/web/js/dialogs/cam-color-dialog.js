// Match a camera's colour to the main camera (vc/camcolor.py, "camcolor" job): the server measures each upper-track
// clip against the main-track picture at the same moment and fits a white balance per file; nothing is written
// until the user ticks the clips here and presses apply (POST /cam-color/{job}/apply, one undo step).
import { html, useEffect, useMemo, useState } from "../lib/h.js";
import { getState, useStore } from "../lib/store.js";
import { setTime } from "../lib/clock.js";
import { api } from "../lib/api.js";
import { fmtSeconds } from "../lib/format.js";
import { submitJob } from "../lib/jobs-actions.js";
import { openModal, Modal } from "../components/overlay.js";
import { Badge, Button, Field, Segmented, Toggle } from "../components/ui.js";
import { Icon } from "../components/icons.js";
import { toast, toastError } from "../components/toast.js";

const enc = encodeURIComponent;
const LIVE = (j) => j.status === "queued" || j.status === "running";

const EXPANDS = [
  { value: "none", label: "只比選取的", title: "只量測選取的片段" },
  { value: "file", label: "同一個檔", title: "選取片段所在檔案，時間軸上所有用到它的上層片段" },
  { value: "camera", label: "同一台攝影機", title: "檔名同機位（CAM_B、C1312 這類）的所有上層片段" },
];
const MASKS = [
  { value: "neutral", label: "白色、灰色物體", title: "只比兩機同時拍到的白色、灰色物體（建議）" },
  { value: "mid", label: "整體中間調", title: "沒有白灰物體時用整個畫面的中間調；草地、膚色多時會被拉偏" },
];
const TONE = { fit: "ok", file: "blue", camera: "warn", set: "neutral", skip: "danger" };
// Results already applied from this page: their button goes back to starting a new match.
const used = new Set();

const signed = (v, d = 0) => (v == null ? "" : `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}`);
const dist = (d) => (d ? Math.hypot(d[0], d[1]).toFixed(1) : "–");
const wbText = (v) => (v ? `色溫 ${v.temp} K，色調 ${signed(v.tint, 1)}${v.sat ? `，飽和度 ${signed(v.sat, 2)}` : ""}` : "");

// The newest camcolor job of this project that covers clip `id` (live first): reopens the dialog on it. Only the
// newest finished one counts (older reports are superseded); once it was applied here, null starts a new match.
export function camColorJob(jobs, pid, id) {
  const mine = jobs.filter((j) => j.pid === pid && j.kind === "camcolor" && ((j.payload || {}).overlays || []).includes(id));
  const done = mine.filter((j) => j.status === "done").sort((a, b) => (b.finished || 0) - (a.finished || 0))[0];
  return mine.find(LIVE) || (done && !used.has(done.id) ? done : null);
}

function Setup({ ids, opts, setOpts }) {
  const set = (k) => (v) => setOpts({ ...opts, [k]: v });
  return html`<p class="modal-text">把上層片段（B 機、C 機…）的白平衡對齊到同一時刻主層鏡頭的畫面：程式在每段的 1/4、1/2、3/4 處同時抽兩機畫面，
      比兩機都拍到的白色、灰色物體，每個檔擬合一組色溫、色調。比完先看並排圖，勾選後才寫入，一次可以復原。</p>
    <${Field} label="範圍" hint=${`已選 ${ids.length} 段；白平衡是每個檔一組，選「同一個檔」比較準`}>
      <${Segmented} size="sm" value=${opts.expand} options=${EXPANDS} onChange=${set("expand")} />
    <//>
    <${Field} label="比對依據">
      <${Segmented} size="sm" value=${opts.mask} options=${MASKS} onChange=${set("mask")} />
    <//>
    <${Toggle} checked=${opts.sat} onChange=${set("sat")} label="草地飽和度也對齊"
      hint="兩機都拍到草地時，每個檔加一個飽和度，讓綠色濃淡一致" />
    <${Toggle} checked=${opts.refitHand} onChange=${set("refitHand")} label="已調過色溫、色調的片段也重新擬合"
      hint="預設只量測不改（手調過或先前套用過的保留）" />
    <div class="note"><${Icon} name="info" size=${15} /><span class="note-text">驗證過的只有戶外日光（Sony A7M5 對 A7M4）；室內混光、夜景還沒驗證過，套用前請看並排圖。
      畫面過曝的白色物體會被誤認成偏色，主層鏡頭本身偏色時會一起跟著偏。</span></div>`;
}

function ClipRow({ c, on, active, toggle, pick }) {
  const can = !!c.set && !c.stale && !c.applied;
  const why = c.applied ? "已套用" : c.stale || c.reason;
  return html`<div class=${`ccm-row${active ? " is-active" : ""}${c.stale ? " is-stale" : ""}`} onClick=${() => pick(c)}>
    <input type="checkbox" checked=${on} disabled=${!can} title=${can ? "套用這段" : c.applied ? "已經是建議值" : c.stale || "這段沒有建議值"}
      onClick=${(e) => e.stopPropagation()} onChange=${(e) => toggle(c.id, e.currentTarget.checked)} />
    <span class="mono dim ccm-t">${fmtSeconds(c.start, 1)}</span>
    <${Badge} tone=${TONE[c.status] || "neutral"}>${c.label}<//>
    <span class="grow ccm-what">${can || c.applied ? wbText(c.set) : wbText(c.was)}${why ? html`<span class="dim">　${why}</span>` : ""}</span>
    <span class="dim ccm-err" title="跟主機位的白灰色差（Lab ab，越小越接近，2 以下看不出差別）">差 ${dist(c.now)} → ${dist(c.after)}</span>
  </div>`;
}

function Report({ pid, job, report, picked, setPicked, view, setView }) {
  const toggle = (id, on) => {
    const next = new Set(picked);
    if (on) next.add(id); else next.delete(id);
    setPicked(next);
  };
  const s = report.summary;
  const count = (key) => report.files.reduce((n, f) => n + f.clips.filter((c) => c[key]).length, 0);
  const stale = count("stale"), applied = count("applied");
  return html`<div class="ccm-sum dim">${s.clips} 段：建議套用 ${s.checked}，${s.skip || 0} 段不建議，${s.set || 0} 段已調過保留${applied ? `，其中 ${applied} 段已套用` : ""}。
      「差」是跟主機位白灰色的差距（${report.tol} 以下看不出差別）。點一段看並排圖。</div>
    ${stale > 0 && html`<div class="note note-warn"><${Icon} name="alert" size=${15} /><span class="note-text">${stale} 段在比對之後調色又改過或已刪除，
      不能照這份結果套用；要重新量測請按「重新設定」。</span></div>`}
    <div class="ccm-body">
      <div class="ccm-list">
        ${report.files.map((f) => html`<div key=${f.id} class="ccm-file">
          <div class="ccm-fhead">
            <b>${f.name}</b><span class="dim">${f.camera ? `${f.camera} 機` : ""}</span>
            <span class="grow"></span>
            <span class="dim">${f.temp != null ? `整檔 ${signed(f.temp, 1)}／${signed(f.tint, 1)}` : "沒有整檔數值"}
              ${f.source === "camera" ? `（借 ${(f.from || []).join("、")}）` : ""}
              ${f.grassNow != null ? `，草地 ${f.grassNow.toFixed(2)} → ${(f.grassAfter ?? f.grassNow).toFixed(2)}` : ""}</span>
          </div>
          ${f.clips.map((c) => html`<${ClipRow} key=${c.id} c=${c} on=${picked.has(c.id)} active=${view && view.id === c.id}
            toggle=${toggle} pick=${setView} />`)}
        </div>`)}
      </div>
      <div class="ccm-view">
        ${view && view.image ? html`
          <div class="ccm-cols dim"><span>目前</span><span>建議</span><span>主機位</span></div>
          <img src=${`/api/projects/${enc(pid)}/cam-color/${enc(job.id)}/image?clip=${enc(view.id)}`} alt="並排比對圖" />
          <div class="row ccm-vfoot">
            <span class="dim">每列一個時間點（${(view.times || []).map((t) => fmtSeconds(t, 1)).join("、")}）</span>
            <span class="grow"></span>
            <${Button} size="sm" kind="ghost" icon="play" onClick=${() => setTime(view.start)}>跳到這段<//>
          </div>`
        : html`<p class="dim ccm-empty">${view ? "這段沒有同時刻的主機位畫面可以比" : "點左邊一段看「目前｜建議｜主機位」並排圖"}</p>`}
      </div>
    </div>`;
}

function CamColorDialog({ close, ids, initial }) {
  const pid = useStore((s) => s.pid);
  const [opts, setOpts] = useState({ expand: "file", mask: "neutral", sat: true, refitHand: false });
  const [jobId, setJobId] = useState(initial ? initial.id : null);
  const job = useStore((s) => (jobId ? s.jobs.find((j) => j.id === jobId) : null));
  const [report, setReport] = useState(null);
  const [picked, setPicked] = useState(new Set());
  const [view, setView] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!job || job.status !== "done" || report) return;
    api.get(`/api/projects/${enc(pid)}/cam-color/${enc(job.id)}`).then((r) => {
      setReport(r);
      const all = r.files.flatMap((f) => f.clips);
      setPicked(new Set(all.filter((c) => c.check && c.set && !c.stale && !c.applied).map((c) => c.id)));
      setView(all.find((c) => ids.includes(c.id) && c.image) || all.find((c) => c.image) || null);
    }).catch((err) => toastError(err, "讀不到比對結果"));
  }, [job && job.status]);

  const start = async () => {
    setBusy(true);
    const j = await submitJob("camcolor", null, { overlays: ids, ...opts }, { quiet: true });
    setBusy(false);
    if (j) {
      setReport(null);
      setJobId(j.id);
    }
  };
  const apply = async () => {
    setBusy(true);
    try {
      const res = await api.post(`/api/projects/${enc(pid)}/cam-color/${enc(job.id)}/apply`,
        { ids: [...picked], label: `對齊主機位色調 ${picked.size} 段` });
      used.add(job.id);
      const skipped = res.skipped || [];
      toast(`已對齊 ${res.applied.length} 段色調${skipped.length ? `，${skipped.length} 段沒套用：${skipped[0].reason}` : ""}`,
        { level: skipped.length ? "warn" : "info" });
      close(true);
    } catch (err) {
      toastError(err, "色調沒有套用");
    } finally {
      setBusy(false);
    }
  };

  const live = job && LIVE(job);
  const failed = job && !live && job.status !== "done";
  let body;
  if (report) body = html`<${Report} pid=${pid} job=${job} report=${report} picked=${picked} setPicked=${setPicked} view=${view} setView=${setView} />`;
  else if (live) body = html`<div class="ccm-wait"><div class="progress"><i style=${`width:${Math.round((job.progress || 0) * 100)}%`}></i></div>
      <span class="dim">${job.message || "排隊中"}；關掉這個視窗也會繼續，比完在調色區按「看比對結果」。</span></div>`;
  else body = html`${failed && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
      <span class="note-text">上次比對沒完成：${job.error || job.message || job.status}</span></div>`}
    <${Setup} ids=${ids} opts=${opts} setOpts=${setOpts} />`;

  const footer = report
    ? html`<${Button} kind="ghost" onClick=${() => { setReport(null); setJobId(null); }}>重新設定<//>
        <span class="grow"></span>
        <${Button} onClick=${() => close(false)}>先不要<//>
        <${Button} kind="primary" busy=${busy} disabled=${!picked.size} onClick=${apply}>套用勾選的 ${picked.size} 段<//>`
    : html`<${Button} onClick=${() => close(false)}>${live ? "在背景繼續" : "取消"}<//>
        ${!live && html`<${Button} kind="primary" busy=${busy} onClick=${start}>開始比對<//>`}`;
  return html`<${Modal} title="對齊主機位色調" width=${report ? 1080 : 620} backdropClose=${false} onClose=${() => close(false)}
      footer=${footer} class="ccm">${body}<//>`;
}

// ids: the upper-track clips picked on the timeline. Reopens the newest job covering the first of them, if any.
export function openCamColorDialog(ids) {
  const { pid, jobs } = getState();
  if (!pid || !ids.length) return Promise.resolve(false);
  const initial = camColorJob(jobs, pid, ids[0]);
  return openModal((close) => html`<${CamColorDialog} close=${close} ids=${ids} initial=${initial} />`);
}

// The button in a clip's colour section: shows a running match, and reopens the last result.
export function CamColorButton({ ids }) {
  const { pid, jobs } = useStore((s) => ({ pid: s.pid, jobs: s.jobs }));
  const job = useMemo(() => (ids.length ? camColorJob(jobs, pid, ids[0]) : null), [jobs, pid, ids.join(",")]);
  const label = !job ? "對齊主機位色調…" : LIVE(job)
    ? (job.status === "running" ? `比對中 ${Math.round((job.progress || 0) * 100)}%` : "比對排隊中")
    : "看比對結果…";
  return html`<${Button} size="sm" icon="palette" title="量測這些片段跟同一時刻主層鏡頭的白平衡差，確認後才套用"
    onClick=${() => openCamColorDialog(ids)}>${label}<//>`;
}
