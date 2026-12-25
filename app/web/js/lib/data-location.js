// Which data folder the projects are read from (vc/datadir.py): switching restarts the server, and the page
// reloads by itself once the new one answers from another folder (lib/events.js onHello).
import { api } from "./api.js";
import { getState, setState } from "./store.js";
import { pickSystemFolder } from "./actions.js";
import { fmtBytes } from "./format.js";
import { confirmDialog } from "../components/overlay.js";
import { toast, toastError } from "../components/toast.js";

const LOW_SPACE = 20 * 1024 ** 3;

const pendingJobs = () => {
  const { jobs, queue } = getState();
  return (jobs || []).filter((j) => j.status === "running" || (j.status === "queued" && !(queue && queue.paused))).length;
};

export function describe(facts) {
  const lines = facts.kind === "home" ? ["這是本機原本的資料位置。"]
    : facts.kind === "existing" ? [`${facts.path}\n裡面有 ${facts.projects} 個專案，剩餘空間 ${fmtBytes(facts.free)}。`]
      : [`會在這裡建立新的資料資料夾，剩餘空間 ${fmtBytes(facts.free)}：\n${facts.path}`,
        "切換後專案列表是空的，可以把備份的 ZIP 匯入到這裡。"];
  if (facts.kind !== "home" && facts.free < LOW_SPACE) lines.push("剩餘空間不多，匯入專案前請先確認夠用。");
  if (facts.limited) lines.push("這顆硬碟是 FAT32 格式，單一檔案不能超過 4 GB，大型影片會存不進去。建議改用 exFAT 或 NTFS。");
  const jobs = pendingJobs();
  if (jobs) lines.push(`還有 ${jobs} 個工作在執行或排隊，切換會中斷執行中的工作。排隊的工作留在目前的位置，切回來後繼續。`);
  lines.push("目前位置的專案不會更動。Video Console 會重新啟動，約需幾秒。");
  return lines.join("\n\n");
}

async function send(path) {
  try {
    const res = await api.post("/api/system/data-location", { path, force: true });
    if (res.restarting) toast("正在切換資料位置，Video Console 重新啟動中…", { duration: 8000 });
    return true;
  } catch (err) {
    toastError(err, "無法切換資料位置");
    return false;
  }
}

// path "" goes back to this computer's own folder.
export async function switchData(path) {
  let facts = { kind: "home" };
  if (path) {
    try {
      facts = await api.post("/api/system/data-location/check", { path });
    } catch (err) {
      toastError(err, "無法使用這個位置");
      return false;
    }
  }
  const { current } = getState().system.dataLocation;
  if (facts.path === current) {
    toast("目前就是使用這個資料位置");
    return false;
  }
  const ok = await confirmDialog({
    title: facts.kind === "home" ? "切回本機的資料位置？" : facts.kind === "new" ? "建立並切換到新的資料位置？" : "切換到這個資料位置？",
    message: describe(facts),
    confirmLabel: facts.kind === "home" ? "切回本機" : facts.kind === "new" ? "建立並切換" : "切換",
    danger: pendingJobs() > 0,
  });
  return ok ? send(facts.kind === "home" ? "" : facts.path) : false;
}

export async function pickData() {
  const picked = await pickSystemFolder("", "選擇資料位置（例如外接硬碟裡的資料夾）");
  return picked ? switchData(picked) : false;
}

// Stop waiting for the folder that could not be used; the projects shown are this computer's already.
export const stayHome = () => send("");

export async function forgetData(path) {
  try {
    const dataLocation = await api.post("/api/system/data-location/forget", { path });
    setState((s) => ({ system: { ...s.system, dataLocation } }));
  } catch (err) {
    toastError(err, "無法移除");
  }
}
