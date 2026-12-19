// Engines page, sound library tab: where SoundVault is. This computer's SoundVault listens on 127.0.0.1:8766;
// another computer's is reached over Tailscale at the address its tray copies (https://<host>.ts.net:8767).
// A remote library's sounds are downloaded here when played or added, then kept for the next use.
// Like the voice tab, the test checks the typed address, so it works before saving.
import { html, useState, useEffect } from "../lib/h.js";
import { useStore } from "../lib/store.js";
import { api } from "../lib/api.js";
import { saveSettings } from "../lib/actions.js";
import { Button, Field, TextInput } from "../components/ui.js";
import { Icon } from "../components/icons.js";
import { toast } from "../components/toast.js";

const URL_RE = /^https?:\/\/[^\s/@]+/;
const DEFAULT_URL = "http://127.0.0.1:8766";

// Only the origin is kept, as the server does: the tray's address may end in / or /guide.
const origin = (v) => {
  const m = v.trim().match(/^(https?:\/\/[^\s/?#@]+)/i);
  return m ? m[1] : v.trim();
};

function Result({ result }) {
  if (!result) return null;
  if (result.error) {
    return html`<div class="note note-danger" role="status">
      <${Icon} name="x-circle" size=${15} /><span class="note-text"><b>測試失敗</b>：${result.message}</span>
    </div>`;
  }
  return html`<div class="note note-ok" role="status"><${Icon} name="check-circle" size=${15} />
    <span class="note-text">已連上${result.remote ? "遠端" : "本機"} SoundVault ${result.version || ""}</span></div>`;
}

export function SoundVaultTab() {
  const saved = useStore((s) => s.settings.soundvault);
  const savedUrl = (saved && saved.url) || DEFAULT_URL;
  const [url, setUrl] = useState(savedUrl);
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState(null);
  useEffect(() => setUrl(savedUrl), [savedUrl]);

  const base = origin(url);
  const dirty = base !== savedUrl;
  const urlError = !base ? "請填寫 SoundVault 位址" : URL_RE.test(base) ? "" : "必須是 http:// 或 https:// 開頭的網址";

  const save = async () => {
    setBusy("save");
    if (await saveSettings({ soundvault: { url: base } })) toast("已儲存音效庫位址", { level: "success" });
    setBusy("");
  };

  const test = async () => {
    setBusy("test");
    setResult(null);
    try {
      setResult(await api.post("/api/soundvault/test", { url: base }));
    } catch (err) {
      setResult({ error: true, message: err.message });
    }
    setBusy("");
  };

  return html`<div class="eng-pane">
    <p class="eng-intro">剪輯畫面素材區的「音效庫」來自 SoundVault。用這台電腦的 SoundVault 就維持預設位址；
      要用另一台電腦的，先在那台 SoundVault 的系統匣勾選「開放遠端存取（Tailscale）」，再按「複製遠端網址」貼到這裡。</p>
    <p class="eng-intro">遠端的聲音在試聽或加入時才下載到這台電腦，下載過的會留著重複使用。兩台電腦都要登入同一個 Tailscale 網路。</p>
    <${Field} label="SoundVault 位址" error=${urlError}
      hint=${`預設 ${DEFAULT_URL}（這台電腦）；遠端例如 https://主機名稱.ts.net:8767`}>
      <${TextInput} mono value=${url} spellcheck=${false} placeholder=${DEFAULT_URL}
        onChange=${(v) => { setUrl(v); setResult(null); }} />
    <//>
    <${Result} result=${result} />
    <footer class="eng-foot">
      ${dirty && html`<span class="eng-dirty">有未儲存的修改</span>`}
      <span class="grow"></span>
      ${savedUrl !== DEFAULT_URL && !dirty && html`<${Button} size="sm" kind="ghost" icon="home"
        onClick=${() => { setUrl(DEFAULT_URL); setResult(null); }}>改回本機<//>`}
      ${dirty && html`<${Button} size="sm" kind="ghost" icon="undo" onClick=${() => { setUrl(savedUrl); setResult(null); }}>還原<//>`}
      <${Button} size="sm" icon="plug" busy=${busy === "test"} disabled=${!!urlError || !!busy} onClick=${test}>測試連線<//>
      <${Button} size="sm" kind="primary" icon="save" busy=${busy === "save"} disabled=${!dirty || !!urlError || !!busy}
        onClick=${save}>儲存<//>
    </footer>
  </div>`;
}
