// SoundVault (the local Envato music and sound-effect library) in the edit view's media bin: search it, see each
// sound's waveform, play it, then "+" puts it at the playhead or a drag puts it on the soundtrack row it lands on.
import { html, useState, useEffect, useRef } from "../lib/h.js";
import { api } from "../lib/api.js";
import { useStore } from "../lib/store.js";
import { clock } from "../lib/clock.js";
import { fmtDuration } from "../lib/format.js";
import { usePref } from "../lib/prefs.js";
import { SV_MIME, addSoundVault } from "../lib/soundvault.js";
import { Button, Chip, IconButton } from "./ui.js";
import { Icon } from "./icons.js";

const KINDS = [
  { id: "", label: "全部" },
  { id: "music", icon: "music", label: "音樂" },
  { id: "sfx", icon: "zap", label: "音效" },
];
const BARS = 40;
const SEARCH_DELAY = 250;

// One shared player: starting a sound stops the one before.
let player = null;
function play(item, onEnd) {
  if (!player) player = new Audio();
  player.pause();
  player.onended = onEnd;
  player.src = `/api/soundvault/assets/${item.id}/file`;
  return player.play();
}
function stop() {
  if (player) player.pause();
}

function Wave({ peaks }) {
  if (!peaks || !peaks.length) return html`<span class="sv-wave sv-wave-empty"><${Icon} name="music" size=${16} /></span>`;
  const step = peaks.length / BARS;
  const bars = Array.from({ length: BARS }, (_, i) => {
    const part = peaks.slice(Math.floor(i * step), Math.max(Math.floor((i + 1) * step), Math.floor(i * step) + 1));
    return Math.max(4, Math.max(...part));
  });
  return html`<svg class="sv-wave" viewBox=${`0 0 ${BARS * 2} 100`} preserveAspectRatio="none" aria-hidden="true">
    ${bars.map((v, i) => html`<rect key=${i} x=${i * 2} y=${(100 - v) / 2} width="1.3" height=${v} />`)}
  </svg>`;
}

export function SoundVaultList() {
  const [kind, setKind] = usePref("vc.bin.svkind", "", (v) => KINDS.some((k) => k.id === v));
  const [query, setQuery] = useState("");
  const [state, setState] = useState({ loading: true, items: [], total: 0, error: null });
  const [playing, setPlaying] = useState(null);
  const [retry, setRetry] = useState(0);
  const vault = useStore((s) => (s.settings.soundvault && s.settings.soundvault.url) || "");
  const seq = useRef(0);

  useEffect(() => {
    const n = ++seq.current;
    const params = new URLSearchParams({ limit: "200", sort: "recent" });
    if (query.trim()) params.set("q", query.trim());
    if (kind) params.set("kind", kind);
    const timer = setTimeout(async () => {
      try {
        const res = await api.get(`/api/soundvault/assets?${params}`);
        if (n === seq.current) setState({ loading: false, items: res.items || [], total: res.total || 0, error: null });
      } catch (err) {
        if (n === seq.current) setState({ loading: false, items: [], total: 0, error: err.message || String(err) });
      }
    }, query ? SEARCH_DELAY : 0);
    return () => clearTimeout(timer);
  }, [kind, query, retry, vault]);
  useEffect(() => stop, []);

  const toggle = (item) => {
    if (playing === item.id) {
      stop();
      return setPlaying(null);
    }
    setPlaying(item.id);
    play(item, () => setPlaying(null)).catch(() => setPlaying(null));
  };
  const dragStart = (e, item) => {
    e.dataTransfer.setData(SV_MIME, JSON.stringify({ id: item.id, name_zh: item.name_zh, name_en: item.name_en, kind: item.kind }));
    e.dataTransfer.effectAllowed = "copy";
  };

  return html`<div class="sv-bin">
    <div class="bin-head">
      <div class="chips">
        ${KINDS.map((k) => html`<${Chip} key=${k.id || "all"} active=${kind === k.id} icon=${k.icon}
          onClick=${() => setKind(k.id)}>${k.label}<//>`)}
      </div>
      <label class="search-box">
        <${Icon} name="search" size=${13} />
        <input type="search" value=${query} placeholder="搜尋音效庫（中英文、標籤）" aria-label="搜尋音效庫"
          onInput=${(e) => setQuery(e.currentTarget.value)} />
      </label>
    </div>
    <div class="bin-list" role="list">
      ${state.error
        ? html`<div class="bin-empty dim"><p>${state.error}</p>
            <${Button} size="sm" icon="refresh" onClick=${() => setRetry(retry + 1)}>重試<//></div>`
        : state.items.map((item) => html`<div key=${item.id} class="sv-item" role="listitem" draggable="true"
            title=${[item.notes, item.author && `作者：${item.author}`].filter(Boolean).join("\n") || item.name_en}
            onDragStart=${(e) => dragStart(e, item)}>
          <button type="button" class=${`sv-play ${playing === item.id ? "active" : ""}`}
            aria-label=${playing === item.id ? "停止試聽" : "試聽"} title=${playing === item.id ? "停止試聽" : "試聽"}
            onClick=${() => toggle(item)}><${Icon} name=${playing === item.id ? "pause" : "play"} size=${14} /></button>
          <span class="sv-text">
            <span class="sv-zh">${item.name_zh || item.name_en || "未命名"}</span>
            <span class="sv-en dim">${item.name_en || ""}</span>
            <${Wave} peaks=${item.peaks} />
          </span>
          <span class="sv-side">
            <span class="bin-dur dim mono">${fmtDuration(item.duration || 0)}</span>
            <${IconButton} icon="plus" size=${15} title="加到播放頭位置"
              onClick=${() => addSoundVault(item, { start: clock.time })} />
          </span>
        </div>`)}
      ${!state.error && !state.loading && !state.items.length && html`<p class="bin-empty dim">
        ${query || kind ? "沒有符合的聲音" : "音效庫是空的，先在 SoundVault 從 Envato 下載"}</p>`}
    </div>
    <div class="bin-foot dim">${state.total ? `共 ${state.total} 個，` : ""}按「＋」放到播放頭，或拖到音軌</div>
  </div>`;
}
