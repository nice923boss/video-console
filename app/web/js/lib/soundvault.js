// SoundVault (the local Envato music and sound-effect library) from the edit view: put one of its sounds on the
// timeline. The server copies the file into the project, places it and logs the use back in SoundVault.
import { api } from "./api.js";
import { getState } from "./store.js";
import { upsertJobs } from "./jobs-actions.js";
import { fmtDuration } from "./format.js";
import { toast, toastError } from "../components/toast.js";

export const SV_MIME = "application/x-vc-soundvault";

export async function addSoundVault(item, { start = 0, audioTrack = null } = {}) {
  const { pid } = getState();
  if (!pid || !item) return null;
  const params = new URLSearchParams({ id: String(item.id), start: String(Math.max(0, Math.round(start * 100) / 100)) });
  if (audioTrack) params.set("audioTrack", audioTrack);
  const name = item.name_zh || item.name_en || "SoundVault 素材";
  try {
    const res = await api.post(`/api/projects/${encodeURIComponent(pid)}/soundvault?${params}`);
    if (res && res.job) upsertJobs([res.job]);
    toast(`「${name}」放到 ${fmtDuration(start)}，處理完就會出現在音軌`, { level: "success", duration: 3000 });
    return res;
  } catch (err) {
    toastError(err, `「${name}」加入失敗`);
    return null;
  }
}
