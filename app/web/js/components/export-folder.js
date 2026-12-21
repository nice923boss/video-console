// Where a project's videos, sound files, SRT and ZIP files go: its own folder (project settings.exportFolder) when
// it has one, else the folder shared by every project (settings export.folder, default <data>/exports). The note
// shows the open project's folder with buttons that change it for this project only and open it. A queued export
// keeps the folder it was queued with (localjobs.py), so projects queued one after another land in their own folders.
import { html, useState } from "../lib/h.js";
import { useStore } from "../lib/store.js";
import { revealSystemFolder, pickSystemFolder, ops } from "../lib/actions.js";
import { Button, IconButton } from "./ui.js";
import { Icon } from "./icons.js";
import { toast } from "./toast.js";

export function defaultExportFolder(dataDir) {
  if (!dataDir) return "";
  return `${dataDir}${dataDir.includes("\\") || !dataDir.includes("/") ? "\\" : "/"}exports`;
}

// The shared folder: settings export.folder, or <data>/exports.
export function useSharedExportFolder() {
  return useStore((s) => (s.settings.export && s.settings.export.folder) || defaultExportFolder(s.system && s.system.dataDir));
}

// A project's own export folder, from the project or its home page summary; "" when it uses the shared one.
export const ownExportFolder = (project) => (project && project.settings && project.settings.exportFolder) || "";

// The open project's export folder: its own, else the shared one.
export function useExportFolder() {
  const shared = useSharedExportFolder();
  const own = useStore((s) => ownExportFolder(s.project));
  return own || shared;
}

// Open the open project's export folder (its own, else the shared one).
export const revealProjectExports = (pid) => revealSystemFolder("exports", pid);

// Set the open project's export folder; "" goes back to the shared one. Not an undo step: undoing an edit must not
// move where the next export goes.
export async function setProjectExportFolder(folder) {
  const res = await ops([{ op: "project.update", patch: { settings: { exportFolder: folder } } }],
    { label: "變更輸出資料夾", undoable: false });
  return !!res;
}

export function ExportFolderNote({ label = "存到", class: cls = "" }) {
  const shared = useSharedExportFolder();
  const own = useStore((s) => ownExportFolder(s.project));
  const pid = useStore((s) => s.pid);
  const folder = own || shared;
  const [picking, setPicking] = useState(false);
  const change = async () => {
    setPicking(true);
    const picked = await pickSystemFolder(folder, "選擇這個專案的輸出資料夾");
    const next = picked && (picked === shared ? "" : picked);
    const saved = picked && next !== own && await setProjectExportFolder(next);
    setPicking(false);
    if (saved) toast(next ? `這個專案之後的輸出存到 ${next}` : `這個專案改回存到共用匯出資料夾 ${shared}`);
  };
  const reset = async () => {
    if (await setProjectExportFolder("")) toast(`這個專案改回存到共用匯出資料夾 ${shared}`);
  };
  const where = own ? `這個專案的輸出資料夾：${own}` : `共用匯出資料夾（這個專案沒有另外指定）：${shared}`;
  return html`<span class=${`export-folder dim ${cls}`} title=${folder ? `${label} ${folder}\n${where}` : ""}>
    <${Icon} name="folder" size=${14} /><span class="export-folder-label">${label}</span>
    <code class="export-folder-path"><bdi>${folder || "輸出資料夾"}</bdi></code>
    <${Button} size="sm" kind="ghost" busy=${picking}
      title="用 Windows 的選擇資料夾視窗挑選；只改這個專案之後的輸出，已排進佇列的照原本的資料夾，舊檔案留在原處"
      onClick=${change}>變更<//>
    ${own && html`<${IconButton} icon="undo" size=${15} title=${`改回共用匯出資料夾 ${shared}`} onClick=${reset} />`}
    <${IconButton} icon="folder-open" size=${15} title="開啟輸出資料夾" onClick=${() => revealProjectExports(pid)} />
  </span>`;
}
