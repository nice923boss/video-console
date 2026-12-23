// A project's material folder (project settings.materialFolder): where its scripts, tools, sources and renders are
// kept, usually outside the app's data. The project settings show and change it; the package dialogs can put its
// files into the ZIP so the work can be picked up again later (materials.py on the server).
import { html, useState, useEffect } from "../lib/h.js";
import { api } from "../lib/api.js";
import { ops, pickSystemFolder, revealSystemFolder } from "../lib/actions.js";
import { fmtBytes } from "../lib/format.js";
import { Button, DraftText, Field, Toggle } from "./ui.js";
import { toast } from "./toast.js";

const url = (pid) => `/api/projects/${encodeURIComponent(pid)}/materials`;

// {folder, exists, files, bytes, skipped, skippedCount, inProject}; null while it is being read, {error} when it
// could not be. A changed folder or `tick` reads it again.
export function useMaterials(pid, folder, tick = 0) {
  const [state, setState] = useState(null);
  useEffect(() => {
    let live = true;
    setState(null);
    api.get(url(pid)).then((d) => live && setState(d),
      (err) => live && setState({ folder, exists: false, files: 0, bytes: 0, error: err.message || "讀取失敗" }));
    return () => { live = false; };
  }, [pid, folder, tick]);
  return state;
}

function describe(status) {
  if (!status) return "正在計算大小…";
  if (status.error) return status.error;
  if (!status.exists) return "找不到這個資料夾：硬碟沒接上，或已搬走、改名";
  const left = status.skippedCount ? `；另有 ${status.skippedCount} 項不打包` : "";
  return `${status.files.toLocaleString()} 個檔案，${fmtBytes(status.bytes)}${left}`;
}

export function MaterialFolderField({ pid, folder }) {
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const status = useMaterials(pid, folder, tick);
  // Not an undo step, like the export folder: it says where files are.
  const save = (next) => ops([{ op: "project.update", patch: { settings: { materialFolder: next } } }],
    { label: next ? "設定素材夾" : "清除素材夾", undoable: false });
  const choose = async () => {
    setBusy(true);
    const picked = await pickSystemFolder(folder, "選擇這支影片的素材夾");
    if (picked && picked !== folder) await save(picked);
    setBusy(false);
  };
  const create = async () => {
    setBusy(true);
    try {
      await api.post(url(pid), { folder, create: true });
      setTick((n) => n + 1);
    } catch (err) {
      toast(err.message, { level: "error" });
    }
    setBusy(false);
  };
  const skipped = status && status.skipped && status.skipped.length
    ? `不打包：${status.skipped.join("、")}${status.skippedCount > status.skipped.length ? "…" : ""}` : undefined;
  return html`<div class="material-folder">
    <${Field} label="資料夾路徑" hint=${folder ? html`<span title=${skipped}>${describe(status)}</span>`
      : "這支影片的腳本、工具、原始素材與算圖結果放在哪裡。設定後，打包專案時可以一起放進 ZIP"}>
      <${DraftText} value=${folder} placeholder="例如：F:\\Downloads\\VC\\vc-my-video" onCommit=${(v) => save(v.trim())} />
    <//>
    <div class="material-folder-actions">
      <${Button} size="sm" icon="folder" busy=${busy} onClick=${choose}>選擇資料夾…<//>
      ${folder && status && status.exists && html`<${Button} size="sm" icon="folder-open"
        onClick=${() => revealSystemFolder("materials", pid)}>開啟<//>`}
      ${folder && status && !status.exists && !status.error && html`<${Button} size="sm" icon="plus" busy=${busy}
        onClick=${create}>建立這個資料夾<//>`}
      ${folder && html`<${Button} size="sm" kind="ghost" title="專案不再記錄素材夾；資料夾和檔案都不會刪除"
        onClick=${() => save("")}>清除<//>`}
    </div>
  </div>`;
}

// Whether a folder goes into the ZIP when the box is ticked. A folder still being measured does (the server says
// so when it cannot be found): leaving it out would make a backup without it, unnoticed.
export const canPack = (folder, status) => !!folder && (!status || status.exists);

// The checkbox in the package dialogs; off and disabled when there is nothing to pack.
export function MaterialToggle({ folder, status, checked, onChange }) {
  const usable = canPack(folder, status);
  const hint = !folder ? "這個專案沒有設定素材夾，可以在分鏡頁的「專案設定」指定"
    : usable && status ? `${folder}：${describe(status)}。腳本、工具與算圖結果一起備份，以後微調不用重做` : describe(status);
  return html`<${Toggle} checked=${checked && usable} disabled=${!usable} onChange=${onChange} label="包含素材夾" hint=${hint} />`;
}
