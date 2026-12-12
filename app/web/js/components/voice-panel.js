// The 聲道 / 降噪 / 去回音 (and 壓縮器, comp-panel.js) part of an audio clip's properties (edit-props.js AudioPanel) and of a shot's own sound
// (insp-edit.js, op "shot.update" on lib/voice-stems.js shotSound): which channel of its file the clip plays, noise reduction learned from a stretch of noise in the clip, and the classic echo remover. The
// preview plays them from stems (lib/voice-stems.js) and the export renders the same (vc/voiceclean.py).
import { html, useState, useEffect } from "../lib/h.js";
import { getState, setState, useStore } from "../lib/store.js";
import { ops } from "../lib/actions.js";
import { api } from "../lib/api.js";
import { clock } from "../lib/clock.js";
import { clamp, fmtSeconds, round } from "../lib/format.js";
import { audioLength, audioSpeed } from "../lib/sequence.js";
import { DEFAULT_DENOISE, DEFAULT_DEREVERB, MAX_SAMPLE, passParams } from "../lib/voice-mix.js";
import { playsLast, showsBusy } from "../lib/voice-stems.js";
import { Field, Slider, Segmented, Toggle, Section, Button, Spinner } from "./ui.js";
import { Icon } from "./icons.js";
import { CompSection } from "./comp-panel.js";
import { toast } from "./toast.js";

const MODES = [
  { value: "fx", label: "處理後" },
  { value: "dry", label: "原音" },
  { value: "delta", label: "只聽被移除的" },
];
const pct = (v) => `${Math.round(v * 100)}%`;
const db = (v) => `${v > 0 ? "+" : ""}${round(v, 1)} dB`;
const update = (op, id, patch, label) => ops([{ op, id, patch }], { label });
const levels = new Map(); // what voice-channels gave, by clip and span: the overview decodes the whole span

// Where the noise sample is taken, in the clip's source file (seconds): {sample} for the I/O range marked on the
// timeline where it lies on the clip, else {at} for the playhead, from which the server searches for a pause
// (vc/voiceclean.py fit_pause). Null when neither is on the clip.
function noiseSample(item, media, range) {
  const start = Number(item.start || 0);
  const len = audioLength(item, media);
  const src = (t) => Number(item.in || 0) + clamp(t - start, 0, len) * audioSpeed(item);
  if (range && range.out > range.in && range.in < start + len && range.out > start) {
    return { sample: { from: round(src(range.in), 3), to: round(Math.min(src(range.out), src(range.in) + MAX_SAMPLE), 3) } };
  }
  if (clock.time < start || clock.time >= start + len) return null;
  return { at: round(src(clock.time), 3) };
}

// What the preview plays of the clip, under the first control of its pass (取樣雜訊, else 去回音, else 聲道): how far
// the pass got while it runs and what plays meanwhile, then that the processed sound plays (or what 預覽試聽 picked).
function StemsStatus({ entry, mode }) {
  if (!entry || !entry.what) return null;
  const meanwhile = playsLast(entry) ? "上次處理好的聲音" : "原音";
  if (showsBusy(entry)) {
    const done = entry.progress == null ? "" : ` ${pct(entry.progress)}`;
    return html`<div class="insp-hint voice-status" role="status"><${Spinner} size=${14} />
      <span>${entry.what}處理中${done}，現在聽到的是${meanwhile}</span></div>`;
  }
  if (!entry.busy && entry.error) {
    return html`<div class="insp-hint warn-text" role="status"><${Icon} name="alert" size=${14} />
      <span>${entry.what}處理失敗：${entry.error}。現在聽到的是${meanwhile}</span></div>`;
  }
  if (!entry.stems) return null;
  const now = mode === "dry" ? "原音（預覽試聽選了原音）"
    : mode === "delta" ? "被移除的聲音（預覽試聽選了只聽被移除的）" : "處理後的聲音";
  return html`<div class="insp-hint voice-status is-done" role="status"><${Icon} name="check" size=${14} />
    <span>已套用${entry.what}，現在聽到的是${now}</span></div>`;
}

function channelLabel(streams, stream, index) {
  if (streams.length > 1) return `音軌 ${stream.stream + 1}・聲道 ${index + 1}`;
  if (stream.channels.length === 2) return `聲道 ${index + 1}（${index ? "右" : "左"}）`;
  return `聲道 ${index + 1}`;
}

function Bars({ peaks }) {
  const d = peaks.map((v, i) => `M${i + 0.5} 24V${round(24 - (v * 24) / 100, 1)}`).join("");
  return html`<svg class="vch-bars" viewBox=${`0 0 ${peaks.length} 24`} preserveAspectRatio="none" aria-hidden="true">
    <path d=${d} /></svg>`;
}

function ChannelRow({ label, on, onPick, children }) {
  return html`<button type="button" role="radio" aria-checked=${on ? "true" : "false"} class=${`vch-row${on ? " on" : ""}`}
    onClick=${onPick}>
    <span class="vch-dot"></span><span class="vch-label">${label}</span>${children}
  </button>`;
}

// Every channel of the clip's file with its level over the clip; picking one plays only that channel, and 混成單聲道
// plays the first stream's channels averaged to one, the same on both sides.
function ChannelSection({ pid, item, media, op, status }) {
  const key = JSON.stringify([pid, item.id, media.file, item.in ?? 0, item.out ?? null]);
  const [got, setGot] = useState({ key: "", streams: null, error: "" });
  useEffect(() => {
    if (levels.has(key)) return setGot({ key, streams: levels.get(key), error: "" });
    let live = true;
    api.post(`/api/projects/${encodeURIComponent(pid)}/voice-channels`, { id: item.id })
      .then((res) => {
        levels.set(key, res.streams);
        if (live) setGot({ key, streams: res.streams, error: "" });
      })
      .catch((err) => {
        if (live && err.status !== 499) setGot({ key, streams: null, error: err.message || String(err) });
      });
    return () => {
      live = false;
    };
  }, [key]);
  const streams = got.key === key ? got.streams : null;
  const error = got.key === key ? got.error : "";
  const pick = item.channel;
  const total = streams ? streams.reduce((n, s) => n + s.channels.length, 0) : 0;
  const set = (channel, label) => update(op, item.id, { channel }, label);
  const monoOf = streams && streams[0] && (streams[0].channels.length > 1 || (pick && pick.mono)) ? streams[0] : null;

  let body;
  if (error) body = html`<div class="insp-hint warn-text"><${Icon} name="alert" size=${14} />無法讀取聲道音量：${error}</div>`;
  else if (!streams) body = html`<div class="insp-hint"><${Spinner} size=${14} />正在讀取各聲道的音量…</div>`;
  else if (total <= 1 && !pick) body = html`<div class="insp-hint">這個檔案只有一個聲道。</div>`;
  else {
    body = html`<div class="vch-list" role="radiogroup" aria-label="播放的聲道">
      <${ChannelRow} label=${streams.length > 1 ? "第一條音軌（混成立體聲）" : "全部聲道（混成立體聲）"} on=${!pick}
        onPick=${() => pick && set(null, "播放全部聲道")} />
      ${monoOf && html`<${ChannelRow} label=${streams.length > 1 ? "第一條音軌（混成單聲道）" : "全部聲道（混成單聲道）"}
        on=${!!pick && !!pick.mono} onPick=${() => !(pick && pick.mono) && set({ stream: monoOf.stream, mono: true }, "混成單聲道")} />`}
      ${streams.map((s) => s.channels.map((c, index) => {
        const label = channelLabel(streams, s, index);
        const on = !!pick && !pick.mono && pick.stream === s.stream && pick.index === index;
        return html`<${ChannelRow} key=${`${s.stream}-${index}`} label=${label} on=${on}
          onPick=${() => !on && set({ stream: s.stream, index }, `只播放${label}`)}>
          <${Bars} peaks=${c.peaks} />
          <span class="vch-db mono">${c.peakDb == null ? "無聲" : `峰值 ${c.peakDb}／平均 ${c.rmsDb} dB`}</span>
        <//>`;
      }))}
    </div>`;
  }
  return html`<${Section} title="聲道" icon="rows" collapsible id="voice-channel">
    ${body}
    ${status}
    <div class="insp-hint">混成單聲道：各聲道平均成一個，左右兩邊一樣大，兩支麥克風分在左右時聽起來不會一邊大一邊小。只選一個聲道時，其他聲道不播放也不匯出，降噪與去回音只處理這個聲道；選的聲道放在左右正中央。</div>
  <//>`;
}

function DenoiseSection({ pid, item, media, op, status }) {
  const dn = { ...DEFAULT_DENOISE, ...(item.denoise || {}), on: !!(item.denoise && item.denoise.on) };
  const set = (patch, label) => update(op, item.id, { denoise: { ...dn, ...patch } }, label);
  const [taking, setTaking] = useState(false);
  const take = async () => {
    const where = noiseSample(item, media, getState().editRange);
    if (!where) return toast("先把播放頭移到這段音訊上，或用 I、O 標出一段雜音", { level: "warn" });
    if (where.sample) return set({ on: true, sample: where.sample }, "取樣雜訊");
    setTaking(true);
    try {
      const res = await api.post(`/api/projects/${encodeURIComponent(pid)}/noise-sample`, { id: item.id, at: where.at });
      set({ on: true, sample: res.sample }, "取樣雜訊");
      const away = Math.max(res.sample.from - where.at, where.at - res.sample.to);
      if (away > 0.05) {
        const side = res.sample.from > where.at ? "往後" : "往前";
        toast(`播放頭這裡是人聲或空檔太短，改取${side} ${away.toFixed(1)} 秒處的空檔`, { title: "取樣雜訊" });
      }
    } catch (err) {
      toast(err.message || String(err), { level: "warn", title: "無法取樣雜訊" });
    } finally {
      setTaking(false);
    }
  };
  const s = dn.sample;
  const off = !dn.on || !s;
  return html`<${Section} title="降噪" icon="wand" collapsible id="voice-denoise">
    <${Toggle} checked=${dn.on} label="開啟降噪" hint=${s ? "" : "先取樣雜訊才會有作用"}
      onChange=${(on) => set({ on }, on ? "開啟降噪" : "關閉降噪")} />
    <div class="row">
      <${Button} size="sm" icon="scan" onClick=${take} busy=${taking}
        title="從播放頭往後找最近的空檔當雜訊樣本（最長 1 秒，碰到人聲就停；往後 10 秒內沒有就往前找）；時間軸上有 I、O 標記且落在這段音訊上時，改用標記的範圍">${s ? "重新取樣雜訊" : "取樣雜訊"}<//>
      ${s && html`<span class="dim mono">檔案內 ${fmtSeconds(s.from, 2)}～${fmtSeconds(s.to, 2)}</span>`}
    </div>
    ${status}
    <div class="insp-hint">把播放頭停在要取樣的附近再按：從播放頭往後找最近一段 0.25 秒以上、只有雜音的空檔（10 秒內找不到就往前找），取最長 1 秒，碰到人聲前就停；無聲（數位靜音）的地方不取。也可以先用 I、O 在時間軸標出一段雜音（0.25 到 10 秒）。</div>
    <${Field} label="強度（Strength）" hint="最多壓低雜音 30 dB">
      <${Slider} value=${dn.strength} min=${0} max=${1} step=${0.01} format=${pct} disabled=${off}
        onCommit=${(v) => set({ strength: round(v, 2) }, "降噪強度")} />
    <//>
    ${[["low", "低頻（Low，250 Hz 以下）"], ["mid", "中頻（Mid）"], ["high", "高頻（High，4 kHz 以上）"]].map(([k, label]) => html`
      <${Field} key=${k} label=${label}>
        <${Slider} value=${dn[k]} min=${0} max=${1} step=${0.01} format=${pct} disabled=${off}
          onCommit=${(v) => set({ [k]: round(v, 2) }, `降噪${label.slice(0, 2)}`)} />
      <//>`)}
    <div class="insp-hint">三個頻段各套用多少強度：100% 照強度降噪，0% 這個頻段不降噪。人聲變悶就調低高頻。</div>
  <//>`;
}

function EchoSection({ item, op, status }) {
  const dr = { ...DEFAULT_DEREVERB, ...(item.dereverb || {}), on: !!(item.dereverb && item.dereverb.on) };
  const set = (patch, label) => update(op, item.id, { dereverb: { ...dr, ...patch } }, label);
  const off = !dr.on;
  const slider = (k, label, format, min = 0) => html`<${Field} key=${k} label=${label}>
    <${Slider} value=${dr[k]} min=${min} max=${1} step=${0.01} format=${format} disabled=${off}
      onCommit=${(v) => set({ [k]: round(v, 2) }, `去回音 ${label}`)} />
  <//>`;
  return html`<${Section} title="去回音" icon="activity" collapsible id="voice-dereverb">
    <${Toggle} checked=${dr.on} label="開啟去回音" hint="不需要取樣，從聲音本身估計房間的殘響"
      onChange=${(on) => set({ on }, on ? "開啟去回音" : "關閉去回音")} />
    ${status}
    ${slider("strength", "強度（Strength）", pct)}
    ${slider("dryness", "乾度（Dryness）", pct)}
    ${slider("release", "釋放（Release）", (v) => `${Math.round(10 * 40 ** v)} ms`)}
    <div class="insp-hint">乾度越高，假設房間越空、去掉越多；釋放越長，聲音越平順但留下較多尾巴，太短會斷斷續續。改這兩個要重新處理這段音訊，其他滑桿立即生效。</div>
    ${slider("bass", "低頻衰減（Bass）", (v) => db(-24 * v))}
    ${slider("body", "厚度（Body）", (v) => db(6 * v), -1)}
    ${slider("tone", "明亮（Tone）", (v) => db(6 * v), -1)}
  <//>`;
}

export function VoicePanel({ project, item, media, op = "audio.update" }) {
  const entry = useStore((s) => (s.voiceStems || {})[item.id]);
  const mode = useStore((s) => (s.voiceMonitor && s.voiceMonitor.id === item.id ? s.voiceMonitor.mode : "fx"));
  useEffect(() => () => setState((s) => (s.voiceMonitor && s.voiceMonitor.id === item.id ? { voiceMonitor: null } : null)),
    [item.id]);
  const p = passParams(item);
  const active = !!p;
  const at = !p ? "" : p.sample ? "denoise" : p.echo ? "echo" : "channel";
  const status = html`<${StemsStatus} entry=${entry} mode=${mode} />`;
  return html`
    <${ChannelSection} pid=${project.id} item=${item} media=${media} op=${op} status=${at === "channel" && status} />
    <${DenoiseSection} pid=${project.id} item=${item} media=${media} op=${op} status=${at === "denoise" && status} />
    <${EchoSection} item=${item} op=${op} status=${at === "echo" && status} />
    <${CompSection} item=${item} op=${op} />
    ${active && html`<${Field} label="預覽試聽" hint="原音是處理前的聲音，沒有補償音量差；只聽被移除的，用來檢查有沒有削到人聲">
      <${Segmented} size="sm" value=${mode} options=${MODES} onChange=${(m) => setState({ voiceMonitor: { id: item.id, mode: m } })} />
    <//>`}
  `;
}
