// 匯出專案: the whole project as one ZIP (a "package" job with fullBackup) that 匯入專案 opens on another
// computer to keep editing. A one-off destination (a USB drive) does not change the project's export folder.
import { html, useState, useEffect } from "../lib/h.js";
import { getState } from "../lib/store.js";
import { api } from "../lib/api.js";
import { navigate, openProject, pickSystemFolder } from "../lib/actions.js";
import { submitJob, submitBatch } from "../lib/jobs-actions.js";
import { fmtBytes } from "../lib/format.js";
import { openModal, Modal } from "../components/overlay.js";
import { Button, Field, Toggle } from "../components/ui.js";
import { Icon } from "../components/icons.js";
import { useExportFolder, useSharedExportFolder } from "../components/export-folder.js";
import { MaterialToggle, canPack, useMaterials } from "../components/material-folder.js";
import { toast } from "../components/toast.js";

const enc = encodeURIComponent;
const p5Count = (project) => Object.values(project.media || {}).filter((m) => !m.trashed && m.p5 && m.p5.page).length;

function ProjectExport({ project, close }) {
  const shared = useExportFolder();  // this project's export folder: its own, else the shared one
  const p5 = p5Count(project);
  const mats = useMaterials(project.id, project.settings.materialFolder);
  const [withMats, setWithMats] = useState(true);
  const [withP5, setWithP5] = useState(true);
  const [latest, setLatest] = useState(false);
  const [folder, setFolder] = useState("");
  const [size, setSize] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.get(`/api/projects/${enc(project.id)}/usage`).then((d) => live && setSize(d.used), () => {});
    return () => { live = false; };
  }, [project.id]);

  const packMats = withMats && canPack(project.settings.materialFolder, mats);
  const total = (size || 0) + (packMats && mats ? mats.bytes : 0);
  const choose = async () => {
    const picked = await pickSystemFolder(folder || shared, "選擇 ZIP 要存放的資料夾（例如隨身碟）");
    if (picked) setFolder(picked === shared ? "" : picked);
  };
  const submit = async () => {
    setBusy(true);
    const job = await submitJob("package", null, { fullBackup: true, includeVideos: true, includeExport: latest,
      includeP5: withP5, includeMaterials: packMats, folder }, { quiet: true });
    setBusy(false);
    if (!job) return;
    toast(`已加入佇列：${job.title}`, {
      action: { label: "查看進度", fn: () => navigate("library", { libraryTab: "exports" }) },
    });
    close(job);
  };

  const footer = html`
    <${Button} onClick=${() => close(null)}>取消<//>
    <${Button} kind="primary" icon="download" busy=${busy} onClick=${submit}>匯出 ZIP<//>`;
  return html`<${Modal} title="匯出專案" width=${560} backdropClose=${false} onClose=${() => close(null)} footer=${footer}
      class="export-dialog">
    <p class="dim exp-lede">把「${project.name}」整個存成一個 ZIP。帶到另一台電腦，在 Video Console 按「匯入專案」選這個檔案，就能接著剪輯。ZIP 會包含：</p>
    <ul class="exp-contents">
      <li><${Icon} name="film" size=${15} />所有鏡頭、版本與影片</li>
      <li><${Icon} name="scissors" size=${15} />剪輯時間軸、字幕與配樂</li>
      <li><${Icon} name="images" size=${15} />匯入的素材</li>
      <li><${Icon} name="message" size=${15} />AI 助理文件與審稿紀錄</li>
      <li><${Icon} name="mic" size=${15} />人聲淨化後的音檔</li>
      ${p5 > 0 && html`<li><${Icon} name="code" size=${15} />p5 動畫原始碼</li>`}
    </ul>
    ${p5 > 0 && html`<${Toggle} checked=${withP5} onChange=${setWithP5} label="附上 p5 動畫原始碼"
      hint=${`${p5} 段影片連結到 p5 原始碼。附上後，另一台電腦找不到原本的資料夾時會改用包內的副本，一樣能改字重算；超過 2 GB 的資料夾不會放進去`} />`}
    <${MaterialToggle} folder=${project.settings.materialFolder} status=${mats} checked=${withMats} onChange=${setWithMats} />
    <${Toggle} checked=${latest} onChange=${setLatest} label="附上最新一次輸出的完整影片"
      hint="成片可以在另一台電腦重新輸出，不附上可以省空間" />
    <${Field} label="ZIP 檔存到" hint=${size != null && (mats || !packMats) ? `${packMats ? "專案素材加素材夾" : "專案素材"}目前約 ${fmtBytes(total)}，ZIP 大小相近` : null}
        after=${folder && html`<${Button} size="sm" kind="ghost" onClick=${() => setFolder("")}>改回輸出資料夾<//>`}>
      <div class="row">
        <code class="grow export-folder-path" title=${folder || shared}><bdi>${folder || shared || "輸出資料夾"}</bdi></code>
        <${Button} size="sm" icon="folder" onClick=${choose}
          title="只有這次存到別的地方（例如隨身碟），不會改變這個專案的輸出資料夾">其他位置…<//>
      </div>
    <//>
  <//>`;
}

// 批次匯出專案: the projects of a home page folder, each as its own full-backup ZIP (one "package" job per
// project; the export lane packs them one after another), all into one folder the user picks.
function FolderExport({ folder, projects, close }) {
  const shared = useSharedExportFolder();
  const [picked, setPicked] = useState(() => new Set(projects.map((p) => p.id)));
  const [withP5, setWithP5] = useState(true);
  const [latest, setLatest] = useState(false);
  const [dest, setDest] = useState("");
  const [sizes, setSizes] = useState({});
  const [mats, setMats] = useState({});
  const [withMats, setWithMats] = useState(true);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    for (const p of projects) {
      api.get(`/api/projects/${enc(p.id)}/usage`).then((d) => live && setSizes((s) => ({ ...s, [p.id]: d.used })), () => {});
      if (p.settings && p.settings.materialFolder) {
        api.get(`/api/projects/${enc(p.id)}/materials`).then((d) => live && setMats((s) => ({ ...s, [p.id]: d })), () => {});
      }
    }
    return () => { live = false; };
  }, [projects]);

  const toggle = (id, on) => setPicked((prev) => {
    const next = new Set(prev);
    if (on) next.add(id);
    else next.delete(id);
    return next;
  });
  const all = picked.size === projects.length;
  const chosen = projects.filter((p) => picked.has(p.id));
  const packMats = (p) => withMats && canPack(p.settings && p.settings.materialFolder, mats[p.id]);
  const sizeOf = (p) => (sizes[p.id] || 0) + (packMats(p) && mats[p.id] ? mats[p.id].bytes : 0);
  const total = chosen.reduce((n, p) => n + sizeOf(p), 0);
  const withFolder = chosen.filter((p) => p.settings && p.settings.materialFolder);
  const lost = withFolder.filter((p) => mats[p.id] && !mats[p.id].exists);
  const sized = chosen.length > 0 && chosen.every((p) => sizes[p.id] != null) && withFolder.every((p) => mats[p.id]);

  const choose = async () => {
    const path = await pickSystemFolder(dest || shared, "選擇 ZIP 要存放的資料夾（例如隨身碟）");
    if (path) setDest(path);
  };
  const submit = async () => {
    setBusy(true);
    const res = await submitBatch(chosen.map((p) => ({ kind: "package", pid: p.id, shotId: null,
      payload: { fullBackup: true, includeVideos: true, includeExport: latest, includeP5: withP5,
        includeMaterials: packMats(p), folder: dest } })));
    setBusy(false);
    if (res && res.jobs.length) close(res);
  };

  const blocked = !picked.size ? "先勾選要匯出的專案" : !dest ? "先選擇 ZIP 要存放的資料夾" : "";
  const footer = html`
    <${Button} onClick=${() => close(null)}>取消<//>
    <${Button} kind="primary" icon="download" busy=${busy} disabled=${!!blocked} title=${blocked || undefined}
      onClick=${submit}>${picked.size ? `匯出 ${picked.size} 個 ZIP` : "匯出 ZIP"}<//>`;
  return html`<${Modal} title="批次匯出專案" width=${600} backdropClose=${false} onClose=${() => close(null)} footer=${footer}
      class="export-dialog">
    <p class="dim exp-lede">把資料夾「${folder.name}」裡勾選的專案各自存成一個 ZIP，放進同一個資料夾。內容和「匯出專案」相同，在佇列裡一個接一個打包；帶到另一台電腦，按「匯入專案」逐一選這些檔案，就能接著剪輯。</p>
    <div class="bx-head">
      <span class="dim">${picked.size} / ${projects.length} 個專案</span>
      <span class="grow"></span>
      <${Button} size="sm" kind="ghost"
        onClick=${() => setPicked(all ? new Set() : new Set(projects.map((p) => p.id)))}>${all ? "全部取消" : "全選"}<//>
    </div>
    <div class="bx-list">
      ${projects.map((p) => html`<label key=${p.id} class="bx-row">
        <input type="checkbox" checked=${picked.has(p.id)} onChange=${(e) => toggle(p.id, e.currentTarget.checked)} />
        <span class="grow bx-name" title=${p.name}>${p.name}</span>
        <span class="dim">${p.clips || 0} 個鏡頭</span>
        <span class="dim mono">${sizes[p.id] != null ? fmtBytes(sizeOf(p)) : ""}</span>
      </label>`)}
    </div>
    <${Toggle} checked=${withP5} onChange=${setWithP5} label="附上 p5 動畫原始碼"
      hint="有影片連結 p5 原始碼的專案才會附上；超過 2 GB 的資料夾不會放進去" />
    <${Toggle} checked=${withMats && withFolder.length > 0} disabled=${!withFolder.length} onChange=${setWithMats} label="包含素材夾"
      hint=${!withFolder.length ? "勾選的專案都沒有設定素材夾（在分鏡頁的「專案設定」指定）"
        : `${withFolder.length} 個專案有設定素材夾，腳本、工具與算圖結果會一起放進各自的 ZIP${lost.length
          ? `；${lost.map((p) => `「${p.name}」`).join("")}的素材夾現在找不到，不會放進去` : ""}`} />
    <${Toggle} checked=${latest} onChange=${setLatest} label="附上最新一次輸出的完整影片"
      hint="成片可以在另一台電腦重新輸出，不附上可以省空間" />
    <${Field} label="ZIP 檔存到" hint=${sized ? `勾選的專案目前約 ${fmtBytes(total)}，ZIP 總大小相近，請確認空間足夠` : null}>
      <div class="row">
        <code class="grow export-folder-path" title=${dest}><bdi>${dest || "還沒選擇資料夾"}</bdi></code>
        <${Button} size="sm" icon="folder" onClick=${choose}
          title="只有這次存到這裡（例如隨身碟），不會改變共用匯出資料夾">選擇資料夾…<//>
      </div>
    <//>
  <//>`;
}

// Export the projects of home page folder `folder` (`projects`: the ones filed in it), each as its own ZIP;
// resolves with the batch result, or null when canceled.
export function openFolderExport(folder, projects) {
  if (!projects.length) {
    toast("資料夾是空的", { level: "warn" });
    return Promise.resolve(null);
  }
  const list = [...projects].sort((x, y) => (y.updated || 0) - (x.updated || 0));
  return openModal((close) => html`<${FolderExport} folder=${folder} projects=${list} close=${close} />`);
}

// Export `pid` (default: the open project) for another computer; resolves with the job, or null when canceled.
export async function openProjectExport(pid = null) {
  if (pid && pid !== getState().pid && !(await openProject(pid, "home"))) return null;
  const project = getState().project;
  if (!project) {
    toast("請先開啟要匯出的專案", { level: "warn" });
    return null;
  }
  return openModal((close) => html`<${ProjectExport} project=${project} close=${close} />`);
}
