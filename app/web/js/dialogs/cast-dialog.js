// Cast editor: the project's characters and the voice, speed and volume each one speaks with, from the
// local Audio8Voice or the VoAI cloud (speaker, style and model), plus the look a picture prompt carries when
// a shot names the character (SB-11). Captions name a speaker from this list;
// every change is a project op, so it travels with the project package and is undoable. Picking an
// Audio8Voice voice prepares it right away (see prepareVoice).
import { html } from "../lib/h.js";
import { getState, useStore } from "../lib/store.js";
import { ops, navigate } from "../lib/actions.js";
import { newId, round } from "../lib/format.js";
import { loadVoices, prepareVoice, prepareJob, isVoai, startAudio8Voice, READING } from "../lib/voice.js";
import { openModal, Modal, confirmDialog, openMenu } from "../components/overlay.js";
import { Button, IconButton, DraftText, NumberInput, Select, Empty, Spinner, Dot } from "../components/ui.js";
import { Icon } from "../components/icons.js";
import { Thumb } from "../components/media.js";
import { openRefPicker } from "../components/ref-picker.js";
import { undoKeyText } from "../lib/keymap.js";

const NONE = [];
const VOAI_MAX_SPEED = 1.5;
const ENGINES = [{ value: "voai", label: "雲端" }, { value: "audio8voice", label: "本機" }];
const update = (id, patch, label) => ops([{ op: "cast.update", id, patch }], { label });
const openSettings = (close) => { close(); navigate("engines", { enginesTab: "voice" }); };

// A saved value missing from the list (offline, or gone upstream) stays visible as the first option.
function keep(list, value, online) {
  if (!value || list.some((o) => o.value === value)) return list;
  return [{ value, label: `${value}${online ? "（VoAI 找不到）" : ""}` }, ...list];
}

function Status({ voice, close }) {
  if (!voice || (voice.loading && !voice.status)) {
    return html`<div class="cast-status"><${Spinner} /><span class="dim">連線 Audio8Voice…</span></div>`;
  }
  if (voice.starting) {
    return html`<div class="cast-status"><${Spinner} />
      <span class="dim">Audio8Voice 沒有開啟，已自動啟動，等待載入模型（${voice.startNote}）…</span></div>`;
  }
  if (!voice.status.online || voice.error) {
    return html`<div class="note note-warn" role="status"><${Icon} name="alert" size=${15} />
      <span class="note-text"><b>Audio8Voice 沒有連線</b>：${voice.error}。人物表仍可編輯，
        要啟動 Audio8Voice 才能挑選本機聲音與生成配音，也可以改用 VoAI 雲端。</span>
      ${voice.status.launchable && html`<${Button} size="sm" icon="play" onClick=${startAudio8Voice}>啟動 Audio8Voice<//>`}
      <${Button} size="sm" icon="refresh" busy=${voice.loading} onClick=${loadVoices}>重新連線<//>
      <${Button} size="sm" kind="ghost" onClick=${() => openSettings(close)}>連線設定<//>
    </div>`;
  }
  const { voices, presets, status } = voice;
  return html`<div class="cast-status">
    <${Dot} tone="ok" />
    <span>Audio8Voice 已連線，${voices.length} 個聲音、${presets.length} 個角色預設</span>
    ${!presets.length && html`<span class="cast-tip dim" title="在 Audio8Voice 視窗按「存成預設…」建立角色">
      （在 Audio8Voice 視窗按「存成預設…」建立角色）</span>`}
    <span class="grow"></span>
    <span class="cast-now dim">目前聲音：${status.voice_name || status.voice || "未選擇"}</span>
    <${IconButton} icon="refresh" size=${15} title="重新讀取聲音與角色預設" disabled=${voice.loading} onClick=${loadVoices} />
  </div>`;
}

function VoaiStatus({ voai, loading, close }) {
  const setup = html`<${Button} size="sm" kind="ghost" onClick=${() => openSettings(close)}>金鑰設定<//>`;
  if (!voai) return html`<div class="cast-status"><${Spinner} /><span class="dim">連線 VoAI 雲端…</span></div>`;
  if (!voai.configured) {
    return html`<div class="cast-status"><${Dot} tone="neutral" />
      <span>VoAI 雲端配音還沒設定金鑰，設定後人物可以改用雲端聲音</span><span class="grow"></span>${setup}</div>`;
  }
  if (!voai.online) {
    return html`<div class="note note-warn" role="status"><${Icon} name="alert" size=${15} />
      <span class="note-text"><b>VoAI 雲端無法使用</b>：${voai.error}</span>
      <${Button} size="sm" icon="refresh" busy=${loading} onClick=${() => loadVoices(true)}>重新連線<//>${setup}
    </div>`;
  }
  const counts = voai.models.map((m) => `${m.version} ${m.speakers.length}`).join("、");
  return html`<div class="cast-status">
    <${Dot} tone="ok" /><span>VoAI 雲端已連線，聲音數：${counts}</span><span class="grow"></span>
    <${IconButton} icon="refresh" size=${15} title="重新讀取 VoAI 聲音" disabled=${loading} onClick=${() => loadVoices(true)} />
  </div>`;
}

const speakerLabel = (sp) => {
  const about = [sp.gender, sp.age ? `${sp.age} 歲` : ""].filter(Boolean).join("，");
  return about ? `${sp.name}（${about}）` : sp.name;
};

// VoAI patches. A speaker or model change keeps the style when the new pick still offers it.
function voaiPatch(member, models, { model = member.model, voice = member.voice }) {
  const m = models.find((x) => x.version === model);
  const sp = m && m.speakers.find((x) => x.name === voice);
  if (m && !sp) return { model, voice: "", voiceName: "", style: "" };
  const styles = sp ? sp.styles : [];
  const style = !sp || styles.includes(member.style) ? member.style || "" : styles[0] || "";
  return { model, voice, voiceName: voice, style };
}

function voaiPicker({ member, voai }) {
  const online = !!(voai && voai.online);
  const models = online ? voai.models : NONE;
  const model = models.find((m) => m.version === member.model);
  const sp = model && model.speakers.find((x) => x.name === member.voice);
  const speakers = keep((model ? model.speakers : NONE).map((x) => ({ value: x.name, label: speakerLabel(x) })), member.voice, online);
  const styles = keep((sp ? sp.styles : NONE).map((x) => ({ value: x, label: x })), member.style, online);
  const versions = keep(models.map((m) => ({ value: m.version, label: m.version })), member.model, online);
  const pick = (choice, label) => update(member.id, voaiPatch(member, models, choice), label);
  return {
    speaker: html`<${Select} value=${member.voice || null} options=${speakers} placeholder="選擇聲音" disabled=${!online}
      title=${online ? "VoAI 的聲音" : "VoAI 雲端無法使用"} onChange=${(v) => pick({ voice: v }, "更換配音聲音")} />`,
    extra: html`<div class="cast-cloud">
      <span class="dim">模型</span>
      <${Select} value=${member.model || null} options=${versions} placeholder="選擇模型" disabled=${!online}
        onChange=${(v) => pick({ model: v }, "更換 VoAI 模型")} />
      <span class="dim">風格</span>
      <${Select} value=${member.style || null} options=${styles} placeholder="選擇風格" disabled=${!online || !sp}
        onChange=${(v) => update(member.id, { style: v }, "更換配音風格")} />
    </div>`,
  };
}

function voiceOptions(member, voices, online) {
  const list = voices.map((v) => ({ value: v.id, label: v.name }));
  if (member.voice && !voices.some((v) => v.id === member.voice)) {
    list.unshift({ value: member.voice, label: `${member.voiceName || member.voice}${online ? "（Audio8Voice 找不到）" : ""}` });
  }
  return list;
}

// An Audio8Voice preset's reading (voice.js READING) for a cast member; fields it leaves out go back to null,
// Audio8Voice's own default.
const presetReading = (p) => Object.fromEntries(READING.map((k) => [k, p[k] ?? null]));
const readingText = (p) => [p.temperature != null && `變化 ${p.temperature}`, p.pause != null && `句間 ${p.pause} 秒`,
  p.comma != null && `逗號 ${p.comma} 秒`, p.pitch != null && `音高 ${p.pitch > 0 ? "+" : ""}${p.pitch} 半音`,
  p.treble != null && `高頻 ${p.treble > 0 ? "+" : ""}${p.treble} dB`,
  p.loudness != null && `${p.loudness} LUFS`].filter(Boolean).join("，");

function presetMenu(e, presets, onPick) {
  openMenu(e, [
    { header: "Audio8Voice 角色預設" },
    ...presets.map((p) => ({ label: p.name, hint: [`${p.voice_name || p.voice}，${p.speed} 倍`, readingText(p)].filter(Boolean).join("，"),
      onClick: () => onPick(p) })),
  ]);
}

// An Audio8Voice member's reading: 語氣變化 (sampling temperature), 句間停頓 (each sentence said on its own with
// this gap), 逗號停頓 (the pauses at a sentence's commas lengthened to at least this), 音高 (semitones, formants
// kept), 高頻 (a high shelf, dB)
// and 響度 (the line normalized to this loudness). Empty: Audio8Voice's default.
function ReadingRow({ member }) {
  const set = (key, label) => (v) => update(member.id, { [key]: v }, label);
  const field = (label, input) => html`<label class="cast-rd"><span class="dim">${label}</span>${input}</label>`;
  return html`<div class="cast-reading">
    <span class="dim" title="Audio8Voice 的朗讀參數；空白用 Audio8Voice 預設（變化 0.8、句子併段念、不拉長逗號、不調音高、高頻與響度）">朗讀</span>
    ${field("變化", html`<${NumberInput} value=${member.temperature ?? null} nullable min=${0.1} max=${1.5} step=${0.05} digits=${2} placeholder="預設"
      title="語氣變化：越大起伏越多也越不穩定，越小越平穩" onCommit=${set("temperature", "人物語氣變化")} />`)}
    ${field("句間", html`<${NumberInput} value=${member.pause ?? null} nullable min=${0} max=${3} step=${0.05} digits=${2} suffix="秒" placeholder="預設"
      title="句間停頓：每句分開念、句子之間停這麼久（成品裡的秒數，不受語速影響）；空白是整段一起念、間隔 0.2 秒" onCommit=${set("pause", "人物句間停頓")} />`)}
    ${field("逗號", html`<${NumberInput} value=${member.comma ?? null} nullable min=${0} max=${1.5} step=${0.02} digits=${2} suffix="秒" placeholder="預設"
      title="逗號停頓：句子裡逗號、頓號處的停頓至少這麼久（成品裡的秒數，只拉長不縮短）；空白照模型自己的停頓" onCommit=${set("comma", "人物逗號停頓")} />`)}
    ${field("音高", html`<${NumberInput} value=${member.pitch ?? null} nullable min=${-6} max=${6} step=${0.1} digits=${1} suffix="半音" placeholder="預設"
      title="音高：整段升高（正）或降低（負）幾個半音，音色與長度不變；會帶進不自然的聲音，一般留空，聲音比本人高或低時先換參考音" onCommit=${set("pitch", "人物音高")} />`)}
    ${field("高頻", html`<${NumberInput} value=${member.treble ?? null} nullable min=${-12} max=${12} step=${0.5} digits=${1} suffix="dB" placeholder="預設"
      title="高頻：4 kHz 以上提高（正）或降低（負）幾 dB，聲音偏悶時調高；空白不調" onCommit=${set("treble", "人物高頻")} />`)}
    ${field("響度", html`<${NumberInput} value=${member.loudness ?? null} nullable min=${-40} max=${-5} step=${1} digits=${1} suffix="LUFS" placeholder="預設"
      title="響度：把每段配音調到這個響度（LUFS，常見旁白 -16 到 -23）；空白不調" onCommit=${set("loudness", "人物響度")} />`)}
  </div>`;
}

function PrepNote({ job }) {
  const running = job.status === "running";
  return html`<span class="cast-prep dim" role="status" title="Audio8Voice 先轉錄這個聲音的參考音，第一句配音就不用在佇列裡等">
    ${running && html`<${Spinner} size=${11} />`}${running ? "準備聲音中…" : "準備聲音排隊中，等顯示卡空出"}</span>`;
}

// The look text and look picture: the text joins the picture prompt of every shot whose description names the
// member; the picture is offered as that shot's reference (insp-generate.js RefField).
function LookRow({ project, member }) {
  const ref = member.lookRef ? project.takes[member.lookRef] || project.media[member.lookRef] || null : null;
  const pick = async () => {
    const id = await openRefPicker(project, { id: "", ref: member.lookRef }, [member.lookRef]);
    if (id && id !== member.lookRef) update(member.id, { lookRef: id }, "設定人物參考圖");
  };
  return html`<div class="cast-look">
    <span class="dim">外觀</span>
    <${DraftText} value=${member.look || ""} maxlength="1000" aria-label="人物外觀"
      placeholder="生圖用，例如：短黑髮、圓框眼鏡、藍色制服；鏡頭描述寫到這個名字時自動帶入"
      onCommit=${(v) => v.trim() !== (member.look || "") && update(member.id, { look: v.trim() }, "人物外觀")} />
    ${ref
      ? html`<button type="button" class="cast-look-ref" title="外觀參考圖，點一下更換" onClick=${pick}>
          <${Thumb} pid=${project.id} path=${ref.thumb || ref.file} ratio="1/1" />
        </button>
        <${IconButton} icon="x" size=${13} title="移除外觀參考圖" onClick=${() => update(member.id, { lookRef: null }, "移除人物參考圖")} />`
      : html`<${Button} size="sm" kind="ghost" icon="image" title="選一張這個人物的參考圖，生圖時可一鍵套用" onClick=${pick}>參考圖<//>`}
  </div>`;
}

function MemberRow({ project, member, lines, voices, presets, online, voai, prep }) {
  const name = member.name || "未命名";
  const remove = async () => {
    if (lines) {
      const ok = await confirmDialog({
        title: `刪除人物「${name}」？`,
        message: `${lines} 句字幕的人物會變成未指定，已生成的配音仍留在音軌上。${undoKeyText()}可以復原。`,
        confirmLabel: "刪除人物",
        danger: true,
      });
      if (!ok) return;
    }
    ops([{ op: "cast.delete", id: member.id }], { label: "刪除人物" });
  };
  const pickVoice = (id) => {
    const v = voices.find((x) => x.id === id);
    update(member.id, { voice: id, voiceName: v ? v.name : member.voiceName || "" }, "更換配音聲音");
    prepareVoice(id);
  };
  const applyPreset = (p) => {
    update(member.id, { voice: p.voice, voiceName: p.voice_name || "", speed: p.speed, ...presetReading(p) }, "套用角色預設");
    prepareVoice(p.voice);
  };
  const cloud = isVoai(member);
  const pickEngine = (engine) => {
    if (engine === (cloud ? "voai" : "audio8voice")) return;
    const clear = { engine, voice: "", voiceName: "", style: "", model: "", ...presetReading({}) };
    if (engine === "audio8voice") return update(member.id, clear, "改用 Audio8Voice 本機配音");
    const model = ((voai && voai.models) || NONE)[0];
    const speed = Number(member.speed ?? 1) > VOAI_MAX_SPEED ? { speed: VOAI_MAX_SPEED } : {};
    return update(member.id, { ...clear, model: model ? model.version : "", ...speed }, "改用 VoAI 雲端配音");
  };
  const picker = cloud ? voaiPicker({ member, voai }) : null;
  return html`<li class="cast-row">
    <${DraftText} value=${member.name || ""} maxlength="40" placeholder="人物名稱" aria-label="人物名稱"
      onCommit=${(v) => v.trim() && v.trim() !== member.name && update(member.id, { name: v.trim() }, "人物名稱")} />
    <div class="cast-voice">
      <${Select} class="cast-engine" value=${cloud ? "voai" : "audio8voice"} options=${ENGINES}
        title="VoAI 雲端或本機 Audio8Voice" onChange=${pickEngine} />
      ${cloud ? picker.speaker : html`
        <${Select} value=${member.voice || null} options=${voiceOptions(member, voices, online)} placeholder="選擇聲音"
          disabled=${!online} title=${online ? "Audio8Voice 的聲音" : "Audio8Voice 沒有連線"} onChange=${pickVoice} />
        <${IconButton} icon="sparkles" size=${15} title=${presets.length ? "套用角色預設（聲音與語速）" : "Audio8Voice 還沒有角色預設"}
          disabled=${!presets.length} onClick=${(e) => presetMenu(e, presets, applyPreset)} />`}
    </div>
    <${NumberInput} value=${Number(member.speed ?? 1)} min=${0.5} max=${cloud ? VOAI_MAX_SPEED : 2} step=${0.05} digits=${2}
      suffix="倍" title=${cloud ? "語速（VoAI 0.5 到 1.5 倍）" : "語速"}
      onCommit=${(v) => update(member.id, { speed: round(v, 2) }, "人物語速")} />
    <${NumberInput} value=${Math.round(Number(member.volume ?? 1) * 100)} min=${0} max=${400} step=${5} digits=${0} suffix="%"
      title=${cloud ? "配音放到音軌時的音量（VoAI 音量偏小，會再加 6dB）" : "配音放到音軌時的音量"} onCommit=${(v) => update(member.id, { volume: round(v / 100, 2) }, "人物音量")} />
    <span class="cast-lines dim">${lines} 句</span>
    <${IconButton} icon="trash" size=${15} title="刪除人物" onClick=${remove} />
    ${cloud && picker.extra}
    ${prep && html`<${PrepNote} job=${prep} />`}
    ${!cloud && html`<${ReadingRow} member=${member} />`}
    <${LookRow} project=${project} member=${member} />
  </li>`;
}

function CastBody({ close }) {
  const { project, voice, jobs } = useStore((s) => ({ project: s.project, voice: s.voice, jobs: s.jobs }));
  if (!project) return null;
  const cast = project.cast || NONE;
  const online = !!(voice && voice.status && voice.status.online && !voice.error);
  const voices = online ? voice.voices : NONE;
  const presets = online ? voice.presets : NONE;
  const lines = (id) => (project.captions || []).filter((c) => c.speaker === id).length;

  const add = (member) => {
    ops([{ op: "cast.add", item: { id: newId("p"), volume: 1, speed: 1, ...member } }], { label: "新增人物" });
    if (member.voice) prepareVoice(member.voice);
  };
  const addBlank = () => {
    const st = online ? voice.status : {};
    add({ name: `人物 ${cast.length + 1}`, voice: st.voice || "", voiceName: st.voice_name || "" });
  };
  const addPreset = (e) => presetMenu(e, presets, (p) => add({ name: p.name, voice: p.voice, voiceName: p.voice_name || "", speed: p.speed, ...presetReading(p) }));

  const footer = html`<span class="modal-foot-note dim"><${Icon} name="info" size=${14} />在字幕屬性替每句字幕選擇人物</span>
    <${Button} icon="sparkles" disabled=${!presets.length} onClick=${addPreset}
      title=${presets.length ? "" : "Audio8Voice 還沒有角色預設"}>從角色預設新增<//>
    <${Button} icon="plus" onClick=${addBlank}>新增人物<//>
    <${Button} kind="primary" onClick=${() => close(null)}>完成<//>`;
  return html`<${Modal} title="人物表" width=${760} footer=${footer} backdropClose=${false} onClose=${() => close(null)} class="cast-dialog">
    <${VoaiStatus} voai=${voice && voice.voai} loading=${!!(voice && voice.loading)} close=${() => close(null)} />
    <${Status} voice=${voice} close=${() => close(null)} />
    ${cast.length
      ? html`<div class="cast-head dim"><span>人物</span><span>聲音</span><span>語速</span><span>音量</span><span></span><span></span></div>
        <ul class="cast-list">
          ${cast.map((m) => html`<${MemberRow} key=${m.id} project=${project} member=${m} lines=${lines(m.id)} voices=${voices}
            presets=${presets} online=${online} voai=${voice && voice.voai} prep=${isVoai(m) ? null : prepareJob(jobs, m.voice)} />`)}
        </ul>`
      : html`<${Empty} icon="users" title="還沒有人物">
          新增旁白或角色，替每個人物挑一個聲音（VoAI 雲端或本機 Audio8Voice），再到字幕屬性指定誰說這句話。<//>`}
  <//>`;
}

export function openCastDialog() {
  if (!getState().project) return Promise.resolve(null);
  loadVoices();
  return openModal((close) => html`<${CastBody} close=${close} />`);
}
