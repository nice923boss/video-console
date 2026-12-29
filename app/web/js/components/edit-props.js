// Right-hand panel of the edit view. A selected soundtrack item, caption, picture-in-picture clip or
// adjustment layer gets its own property panel; anything else falls back to the shot inspector.
import { html, useMemo } from "../lib/h.js";
import { setState, useStore } from "../lib/store.js";
import { ops } from "../lib/actions.js";
import { clock } from "../lib/clock.js";
import { clamp, fmtSeconds, newId, round, shotLabel } from "../lib/format.js";
import { audioLength, audioMedia, audioSpeed, audioTrack, VOICE_TRACK, overlayHeight, fitFrame, fillFrame, fullFit, buildSequence, clipIndexAt, clipSpeed, sequenceDuration } from "../lib/sequence.js";
import { SHRINK_FIT, canPickScreen, mediaBackdrop, pickScreenColor } from "../lib/backdrop-color.js";
import { overlaySpeedPatch, speedOptions } from "../lib/overlay-speed.js";
import { AUDIO_SPEEDS, MIN_SPEED, MAX_SPEED, audioSpeedPatch } from "../lib/audio-speed.js";
import { rowRole, roleOp, duckDb, ROLE_LABELS, DUCK_LEVELS } from "../lib/duck.js";
import { typedRowName, defaultRowName, renameRowOp, MAX_ROW_NAME } from "../lib/audio-names.js";
import { hasKeys, valueAt } from "../lib/keyframes.js";
import { withDips } from "../lib/declip.js";
import { VOICE_STATES, voiceState, voiceClip, voiceEnd, voiceSpan, voiceSpanJob, castMember, generateVoices } from "../lib/voice.js";
import { openCastDialog } from "../dialogs/cast-dialog.js";
import { openCaptionStyleDialog } from "../dialogs/caption-style-dialog.js";
import { DEFAULT_RATE, readChars, maxChars, tooLong, openCaptionCondense } from "../dialogs/caption-condense.js";
import {
  legacySize, styleById, defaultStyleId, resolveStyle, dragScope, setDragScope, setDefaultOps, useForAllOps,
} from "../lib/caption-style.js";
import { Button, IconButton, Field, DraftText, NumberInput, Slider, Segmented, Toggle, Select, Badge, Section, TextArea, useDraft } from "./ui.js";
import { Icon } from "./icons.js";
import { Inspector } from "./inspector.js";
import { ColorSwatches } from "./insp-content.js";
import { OverlayTransform } from "./overlay-transform.js";
import { VoicePanel } from "./voice-panel.js";
import { VoiceRepair } from "./voice-repair.js";
import { GradePanel, GradeEditor } from "./grade-panel.js";
import { fullGrade, isNeutral } from "../lib/grade.js";
import { KeyList, ShiftAllToggle, keyedPatch, useClipTime } from "./key-panel.js";
import { addKeyframe, isStabilized, stabilizeClip, extendCaption } from "./tl-commands.js";
import { extendTarget } from "../lib/caption-extend.js";
import { isStillOverlay, overlayExtendMany, overlayExtendTarget } from "../lib/overlay-extend.js";
import { mergeTextTarget, moveHeadTarget, moveTailTarget, splitTextTarget } from "../lib/caption-split.js";
import { StabilizeSettings } from "./stab-panel.js";
import { P5TextField, P5MoveField } from "./p5-panel.js";
import { movableCard } from "../lib/alpha-move.js";
import { NameCardField } from "../dialogs/namecard-dialog.js";
import { CamColorButton } from "../dialogs/cam-color-dialog.js";
import { dropSelected } from "./tl-lift.js";
import { clipKeysHint, isTextKey, keyHint, keyLabel, undoKeyText } from "../lib/keymap.js";
import { releaseFocus } from "../lib/keys.js";
import { multiAudio } from "./tl-audio-sel.js";
import { multiClip } from "./tl-clip-sel.js";
import { multiMix } from "./tl-mix-sel.js";
import { MixPanel } from "./mix-panel.js";
import { findLoud, playGain } from "./tl-wave.js";
import { toast } from "./toast.js";
import { seekShown } from "./tl-view.js";
import { CHOICES as GAIN_CHOICES, dbToGain } from "../dialogs/import-gain.js";
import { DEFAULT_CHROMA } from "../lib/chroma.js";
import { parseGlossary, glossaryHits, fixHits, hitText } from "../lib/glossary.js";

const MAX_TIME = 36000;
// 輸出聲道 of an audio clip (opfields.py AUDIO_FIELDS output, export.py output_pan).
const OUTPUT_LABELS = { "": "立體聲", left: "左聲道", right: "右聲道", mono: "單聲道" };
const OUTPUT_HINTS = {
  "": "照原本的左右聲道播放",
  left: "混成單聲道後只從左聲道出聲，右聲道沒有這段聲音；KTV 可把原唱放左、伴奏放右",
  right: "混成單聲道後只從右聲道出聲，左聲道沒有這段聲音；KTV 可把伴奏放右、原唱放左",
  mono: "混成單聲道，左右聲道一樣；只聽一邊也聽得到，適合 KTV 影片裡的音效與旁白",
};
const MIN_LEN = 0.1;
const POSITIONS = [
  { value: "top", label: "上方" },
  { value: "middle", label: "中間" },
  { value: "bottom", label: "下方" },
];

const DRAG_SCOPES = [
  { value: "one", label: "只移動這句" },
  { value: "style", label: "同樣式全部", title: "拖曳一句字幕，用同一個樣式的字幕都移到那裡" },
];
// The same setting in the multi-caption panel: "one" moves the captions selected together (player.js togetherWith).
const BATCH_DRAG_SCOPES = [
  { value: "one", label: "選取的這幾句", title: "拖曳其中一句，選取的字幕都移到同一個位置" },
  { value: "style", label: "同樣式全部", title: "拖曳一句字幕，用同一個樣式的字幕都移到那裡" },
];

const updateAudio = (id, patch, label) => ops([{ op: "audio.update", id, patch }], { label });
const updateCaption = (id, patch, label, coalesce = null) => ops([{ op: "caption.update", id, patch }], { label, coalesce });
const closePanel = () => setState({ editSel: null });

function Head({ icon, title, sub }) {
  return html`<header class="insp-head">
    <div class="insp-icon"><${Icon} name=${icon} size=${22} /></div>
    <div class="insp-title">
      <h2 title=${title}>${title}</h2>
      <span class="insp-sub">${sub}</span>
    </div>
    <div class="insp-nav">
      <${IconButton} icon="x" size=${16} title=${`回到鏡頭屬性${keyHint("edit.deselect")}`} onClick=${closePanel} />
    </div>
  </header>`;
}

function Seconds({ value, onCommit, min = 0, max = MAX_TIME, nullable = false, placeholder = "" }) {
  return html`<${NumberInput} value=${value} onCommit=${onCommit} min=${min} max=${max} step=${0.1} digits=${3}
    suffix="秒" nullable=${nullable} placeholder=${placeholder} />`;
}

function AudioPanel({ project, item }) {
  const media = audioMedia(project, item);
  const full = media && media.duration ? Number(media.duration) : 0;
  const start = Number(item.start || 0);
  const tIn = Number(item.in || 0);
  const len = audioLength(item, media);
  const outLimit = full > 0 ? full : MAX_TIME;
  const name = item.name || (media && media.name) || "音訊";
  const pct = (v) => `${Math.round(v * 100)}%`;
  const local = useClipTime(start, len, (item.keyframes || []).length > 0);
  const here = () => clamp(clock.time - start, 0, len);
  const remove = () => {
    closePanel();
    ops([{ op: "audio.delete", id: item.id }], { label: "移除音軌" });
  };
  // 壓低爆音: dips multiplied into the volume keyframes the clip already has, so hand-made keys keep their shape.
  const declip = async () => {
    const room = 200 - (item.keyframes || []).filter((k) => "volume" in k).length;
    const found = await findLoud(project.id, media, tIn, len, audioSpeed(item), (t) => playGain(item, t, len), room);
    if (!found) return toast("這段音訊的波形沒有音量資料，無法偵測爆音", { level: "warn" });
    if (!found.spans.length) return toast("這段音訊沒有爆音");
    if (!(await updateAudio(item.id, { keyframes: withDips(item, found.keys, len) }, "壓低爆音"))) return;
    toast(`已壓低 ${found.spans.length} 段爆音`);
  };
  // Same piece of the file at another speed, pitch kept; the length on the timeline follows.
  const speed = audioSpeed(item);
  const changeSpeed = async (v) => {
    if (v == null || Math.abs(v - speed) < 1e-4) return;
    const { patch, cut } = audioSpeedPatch(project, item, v);
    if (!(await updateAudio(item.id, patch, "音軌變速")) || !cut) return;
    toast("放慢後會蓋到同一軌的下一段音訊，出點往前收，後段聲音沒有放進來", { level: "warn", duration: 4000 });
  };
  // Ducking (AU-02): the role is the whole row's, the 人聲 switch this clip's alone.
  const tracks = project.tracks || {};
  const row = audioTrack(item);
  const role = rowRole(tracks, row);
  const db = duckDb(project.settings);

  return html`<div class="insp-shot">
    <${Head} icon=${item.muted ? "volume-x" : "music"} title=${name}
      sub=${html`開始 ${fmtSeconds(start, 2)}<i></i>長 ${fmtSeconds(len, 2)}${item.speed && item.speed !== 1 ? html`<i></i>${item.speed}x` : ""}${item.muted ? html`<i></i><span class="warn-text">靜音</span>` : ""}`} />
    <div class="insp-scroll">
      ${!media && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
        <span class="note-text">找不到這條音軌的音訊檔，可能已從素材庫刪除。匯出時會略過它。</span></div>`}
      ${item.captionId && html`<div class="note note-info"><${Icon} name="mic" size=${15} />
        <span class="note-text">這是一句字幕的 AI 配音。修改字幕文字或人物後，到字幕屬性重新生成會換掉這條音軌。</span>
        <${Button} size="sm" icon="captions" disabled=${!(project.captions || []).some((c) => c.id === item.captionId)}
          onClick=${() => setState({ editSel: { type: "caption", id: item.captionId } })}>選取字幕<//>
      </div>`}
      <${Field} label="名稱">
        <${DraftText} value=${item.name || ""} placeholder=${name} maxlength="120"
          onCommit=${(v) => updateAudio(item.id, { name: v.trim() }, "音軌名稱")} />
      <//>
      <${Field} label="標籤顏色" hint="時間軸上的這段音訊會整段染色，方便分辨真人錄音、AI 配音等；在片段上按右鍵也能設定">
        <${ColorSwatches} value=${item.color ?? null} onChange=${(color) => updateAudio(item.id, { color }, "修改標籤顏色")} />
      <//>
      <${Field} label="所在音軌名稱" hint="整條音軌共用，顯示在時間軸左側；清空恢復預設名稱，也可以雙擊時間軸上的軌道名稱修改">
        <${DraftText} value=${typedRowName(project, row)} placeholder=${defaultRowName(project, row)} maxlength=${MAX_ROW_NAME}
          onCommit=${(v) => {
            const op = renameRowOp(project, row, v);
            if (op) ops([op], { label: v.trim() ? `音軌命名「${v.trim()}」` : "音軌恢復預設名稱" });
          }} />
      <//>
      <${Field} label="在序列中的開始時間" hint="也可以直接在時間軸上拖曳音軌">
        <${Seconds} value=${start} onCommit=${(v) => updateAudio(item.id, { start: v }, "移動音軌")} />
      <//>
      <div class="row-2">
        <${Field} label="入點（檔案內）">
          <${Seconds} value=${tIn} max=${Math.max(0, (item.out ?? outLimit) - MIN_LEN)}
            onCommit=${(v) => updateAudio(item.id, { in: v }, "修改音軌入點")} />
        <//>
        <${Field} label="出點（檔案內）">
          <${Seconds} value=${item.out ?? null} min=${tIn + MIN_LEN} max=${outLimit} nullable placeholder="檔案結尾"
            onCommit=${(v) => updateAudio(item.id, { out: v != null && full > 0 && v >= full - 1e-3 ? null : v }, "修改音軌出點")} />
        <//>
      </div>
      <${Field} label=${`速度${keyHint("edit.speed")}`} hint=${`播快或播慢，音調不變；長度跟著改，入點出點不動。${MIN_SPEED} 到 ${MAX_SPEED} 倍${
        item.shotId ? "。這是分離出的原聲，改速度後會跟畫面對不上" : ""}`}>
        <div class="row insp-speed">
          <${NumberInput} class="audio-speed-num" value=${speed} min=${MIN_SPEED} max=${MAX_SPEED} step=${0.05} digits=${2}
            suffix="x" onCommit=${changeSpeed} />
          ${AUDIO_SPEEDS.map((v) => html`<${Button} size="sm" kind=${Math.abs(v - speed) < 1e-4 ? "primary" : "ghost"}
            onClick=${() => changeSpeed(v)}>${v}x<//>`)}
        </div>
      <//>
      <${Field} label="音量" hint=${hasKeys(item, "volume") ? "音量有關鍵幀：這裡顯示並改寫播放頭位置的音量"
        : "100% 是原始音量，最高 400%；預覽播放最高只到 100%"}>
        <${Slider} value=${Number(valueAt(item, "volume", local, 1))} min=${0} max=${4} step=${0.05} format=${pct}
          onCommit=${(v) => updateAudio(item.id, keyedPatch(item, here(), { volume: round(v, 2) }), "音軌音量")} />
      <//>
      ${media && html`<div class="row"><${Button} size="sm" icon="volume" onClick=${declip}
        title="找出這段音訊超過滿格（時間軸波形變紅）的地方，加音量關鍵幀自動壓低到不爆音；已有的關鍵幀會保留">壓低爆音<//></div>`}
      <${KeyList} item=${item} start=${start} length=${len} local=${local}
        update=${(patch, label) => updateAudio(item.id, patch, label)}
        onAdd=${() => addKeyframe(project, null, { type: "audio", id: item.id })} />
      <div class="row-2">
        <${Field} label="淡入">
          <${Seconds} value=${Number(item.fadeIn || 0)} max=${30} onCommit=${(v) => updateAudio(item.id, { fadeIn: v }, "音軌淡入")} />
        <//>
        <${Field} label="淡出">
          <${Seconds} value=${Number(item.fadeOut || 0)} max=${30} onCommit=${(v) => updateAudio(item.id, { fadeOut: v }, "音軌淡出")} />
        <//>
      </div>
      <${Field} label="輸出聲道" hint=${OUTPUT_HINTS[item.output || ""]}>
        <${Segmented} size="sm" value=${item.output || ""}
          options=${Object.entries(OUTPUT_LABELS).map(([value, label]) => ({ value, label }))}
          onChange=${(v) => updateAudio(item.id, { output: v || null }, `輸出聲道：${OUTPUT_LABELS[v]}`)} />
      <//>
      <${Toggle} checked=${!!item.muted} label="靜音" hint="保留在時間軸上，但預覽與匯出都不播放"
        onChange=${(muted) => updateAudio(item.id, { muted }, muted ? "音軌靜音" : "取消靜音")} />
      <${Field} label="所在音軌的用途" hint=${role === "bgm" ? "這條音軌遇到人聲自動降低，說完再拉回"
        : role === "speech" ? "背景音樂軌在這條音軌出聲時自動降低" : "一般音軌不參與自動避讓，適合放音效"}>
        <${Segmented} size="sm" value=${role} onChange=${(r) => ops([roleOp(tracks, row, r)], { label: `音軌用途：${ROLE_LABELS[r]}` })}
          options=${(row === VOICE_TRACK ? ["", "speech"] : ["", "speech", "bgm"]).map((r) => ({ value: r, label: ROLE_LABELS[r] }))} />
      <//>
      ${role === "bgm" && html`<${Field} label="遇到人聲降低" hint="整個專案的背景音樂軌共用這個幅度">
        <${Segmented} size="sm" value=${db} options=${DUCK_LEVELS.map((d) => ({ value: d, label: `${d} dB` }))}
          onChange=${(d) => ops([{ op: "project.update", patch: { settings: { duckDb: d } } }], { label: `背景音樂降低 ${d} dB` })} />
      <//>`}
      ${!role && html`<${Toggle} checked=${!!item.speech} label="這段是人聲"
        hint="只把這一段算成人聲：背景音樂軌遇到它會自動降低"
        onChange=${(speech) => updateAudio(item.id, { speech }, speech ? "標成人聲" : "取消標成人聲")} />`}
      ${!item.captionId && html`<${Toggle} checked=${!!item.fixed} label="固定在時間軸"
        hint="開啟連動時，移動、刪除或修剪鏡頭也不會帶動這條音軌，適合跟著節拍剪的配樂"
        onChange=${(fixed) => updateAudio(item.id, { fixed }, fixed ? "固定音軌" : "取消固定音軌")} />`}
      ${media && html`<${VoicePanel} project=${project} item=${item} media=${media} />`}
      ${media && html`<div class="src-info dim">
        <${Icon} name="music" size=${14} /><span class="grow">${media.name || media.file}</span>
        <span class="mono">${full > 0 ? fmtSeconds(full, 2) : "長度未知"}</span>
      </div>`}
      <div class="row">
        <${Button} size="sm" icon="skip-back" onClick=${() => seekShown(start)}>跳到開頭<//>
        <${Button} size="sm" icon="arrow-right" onClick=${() => updateAudio(item.id, { start: round(clock.time, 3) }, "移動音軌")}
          title="把這條音軌的開頭對齊目前播放頭">移到播放頭<//>
      </div>
    </div>
    <div class="insp-foot">
      <span class="insp-hint dim">${clipKeysHint("移除")}</span>
      <span class="grow"></span>
      <${Button} kind="danger" icon="trash" onClick=${remove}>移除音軌<//>
    </div>
  </div>`;
}

function OverlayPanel({ project, item }) {
  const media = (project.media || {})[item.mediaId];
  const video = !!media && media.kind === "video";
  const full = video && media.duration ? Number(media.duration) : 0;
  const start = Number(item.start || 0);
  const tIn = Number(item.in || 0);
  const len = Number(item.length || 0);
  const speed = video ? clipSpeed(item, "video") : 1; // file seconds per timeline second
  // Timeline seconds left in the file from file second `v` at this speed (3 decimals, rounded down).
  const fileLeft = (v) => Math.floor(((full - v) / speed) * 1000 + 1e-6) / 1000;
  const layers = project.layers || [];
  const li = layers.findIndex((l) => l.id === item.layer);
  const track = li >= 0 ? layers[li].name || `畫面 ${li + 2}` : "畫面軌";
  const name = item.name || (media && media.name) || "片段";
  const pct = (v) => `${Math.round(v * 100)}%`;
  const update = (patch, label) => ops([{ op: "overlay.update", id: item.id, patch }], { label });
  const keyed = (item.keyframes || []).length > 0;
  const local = useClipTime(start, len, keyed);
  const at = (f, fallback) => Number(valueAt(item, f, local, fallback));
  // Fields with keyframes change their key at the playhead.
  const set = (values, label) => update(keyedPatch(item, clamp(clock.time - start, 0, len), values), label);
  // An image or still runs on to the next clip on its track, else to the video end (the E key, lib/overlay-extend.js).
  const still = isStillOverlay(project, item);
  const videoEnd = useMemo(() => (still ? sequenceDuration(buildSequence(project)) : 0), [project, still]);
  const extend = still ? overlayExtendTarget(project, item.id, videoEnd) : null;
  const extendWhere = extend && extend.to === "end" ? "影片結尾" : "下一段";
  const fw = Number(project.settings.width);
  const fh = Number(project.settings.height);
  const remove = () => {
    closePanel();
    ops([{ op: "overlay.delete", id: item.id }], { label: "移除片段" });
  };
  // Same footage at another speed: the length on the timeline follows, up to the next clip on the track.
  const changeSpeed = async (v) => {
    if (v === speed) return;
    const { patch, cut } = overlaySpeedPatch(project, item, media, v);
    if (!(await update(patch, "變速")) || !cut) return;
    toast(cut === "next" ? `放慢後會蓋到同一軌的下一個片段，長度停在 ${fmtSeconds(patch.length, 2)}，後段畫面沒有放進來`
      : `素材到結尾為止，長度停在 ${fmtSeconds(patch.length, 2)}`, { level: "warn", duration: 4000 });
  };

  return html`<div class="insp-shot">
    <${Head} icon=${video ? "video" : "image"} title=${name}
      sub=${html`${track}<i></i>${speed !== 1 ? html`${speed}x<i></i>` : ""}開始 ${fmtSeconds(start, 2)}<i></i>長 ${fmtSeconds(len, 2)}`} />
    <div class="insp-scroll">
      ${!media && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
        <span class="note-text">找不到這個片段的素材檔，可能已從素材庫刪除。匯出時會略過它。</span></div>`}
      <${Field} label="名稱">
        <${DraftText} value=${item.name || ""} placeholder=${name} maxlength="120"
          onCommit=${(v) => update({ name: v.trim() }, "片段名稱")} />
      <//>
      <div class="row-2">
        <${Field} label="開始" hint="也可以在時間軸上拖曳，上下拖曳換軌道">
          <${Seconds} value=${start} onCommit=${(v) => update({ start: v }, "移動片段")} />
        <//>
        <${Field} label="長度">
          <${Seconds} value=${len} min=${MIN_LEN} max=${video ? (full > 0 ? fileLeft(tIn) : MAX_TIME) : Math.max(600, len)}
            onCommit=${(v) => update({ length: v }, "修剪片段")} />
        <//>
      </div>
      ${video && html`<div class="row-2">
        <${Field} label="入點（檔案內）">
          <${Seconds} value=${tIn} max=${full > 0 ? Math.max(0, full - MIN_LEN) : MAX_TIME}
            onCommit=${(v) => update(full > 0 ? { in: v, length: Math.min(len, fileLeft(v)) } : { in: v }, "修改片段入點")} />
        <//>
        <${Field} label=${`速度${keyHint("edit.speed")}`}
          hint="同一段畫面播快或播慢，聲音一起變速；放慢時片段變長，碰到同一軌下一個片段就停住">
          <${Select} class="insp-speed" value=${speed} options=${speedOptions(speed)} onChange=${changeSpeed} />
        <//>
      </div>`}
      <${Toggle} checked=${!!item.full} label=${`滿版${keyHint("edit.overlayFull")}`}
        hint=${item.full ? "滿版中：整張素材放滿畫框，下面的位置、大小、裁剪與旋轉先保留不用，關掉就回到原本的樣子"
          : "一鍵讓整張素材放滿畫框，不用刪掉位置、大小、裁剪與旋轉；關掉就回到原本的樣子"}
        onChange=${(on) => update({ full: on }, on ? "開啟滿版" : "關閉滿版")} />
      ${item.full && html`<${FullShrinkField} project=${project} items=${[item]} />`}
      ${keyed && html`<${ShiftAllToggle} />`}
      <${OverlayTransform} project=${project} item=${item} media=${media} local=${local} />
      ${media && html`<${OverlayGradeSection} item=${item} video=${video} />`}
      <${ChromaField} chroma=${item.chroma} update=${update} />
      ${video && html`<${StabilizeField} item=${item} media=${media} />`}
      ${video && media.namecard && html`<${NameCardField} media=${media} />`}
      ${movableCard(project, { type: "overlay", id: item.id }) && html`<${P5MoveField} item=${item} x=${at("x", 0)} y=${at("y", 0)}
        width=${fw} height=${fh} />`}
      ${video && !media.namecard && (media.alphaCodec || media.p5) && html`<${P5TextField} key=${media.id} media=${media} />`}
      ${video && media.hasAudio && html`<${Field} label="音量" hint="100% 是原始音量，最高 400%；預覽播放最高只到 100%">
        <${Slider} value=${at("volume", 1)} min=${0} max=${4} step=${0.05} format=${pct}
          onCommit=${(v) => set({ volume: round(v, 2) }, "片段音量")} />
      <//>`}
      <${KeyList} item=${item} start=${start} length=${len} local=${local} update=${update}
        onAdd=${() => addKeyframe(project, null, { type: "overlay", id: item.id })} />
      ${media && html`<div class="src-info dim">
        <${Icon} name=${video ? "video" : "image"} size=${14} /><span class="grow">${media.name || media.file}</span>
        <span class="mono">${full > 0 ? fmtSeconds(full, 2) : video ? "長度未知" : "圖片"}</span>
      </div>`}
      <div class="row">
        <${Button} size="sm" icon="skip-back" onClick=${() => seekShown(start)}>跳到開頭<//>
        <${Button} size="sm" icon="arrow-right" onClick=${() => update({ start: round(clock.time, 3) }, "移動片段")}
          title="把這個片段的開頭對齊目前播放頭">移到播放頭<//>
        <${Button} size="sm" icon="arrow-down" onClick=${() => dropSelected(project, buildSequence(project), { type: "overlay", id: item.id })}
          title=${`移回畫面軌${keyHint("edit.dropDown")}：下方是蓋得住它的「空白」鏡頭就補回原位，否則插在最近的鏡頭交界`}>移回畫面軌<//>
        ${still && html`<${Button} size="sm" icon="skip-forward" disabled=${!!extend.error}
          title=${extend.error || `結尾${extend.shortened ? "縮到" : "延長到"}${extend.to === "next" ? "同一軌下一段的開頭" : "影片結尾，也就是畫面軌最後一個鏡頭的結尾"}${keyHint("edit.extendCaption")}`}
          onClick=${() => extendCaption(project, buildSequence(project), { type: "overlay", id: item.id })}
          >${extend.shortened ? "縮到" : "延長到"}${extendWhere}<//>`}
      </div>
    </div>
    <div class="insp-foot">
      <span class="insp-hint dim">${clipKeysHint("移除")}</span>
      <span class="grow"></span>
      <${Button} kind="danger" icon="trash" onClick=${remove}>移除片段<//>
    </div>
  </div>`;
}

// Ticked when the clip shows a stabilized copy of its video (a library item made by a "stabilize" job).
function StabilizeField({ item, media }) {
  const { pid, jobs } = useStore((s) => ({ pid: s.pid, jobs: s.jobs }));
  const rendering = jobs.some((j) => j.pid === pid && j.kind === "stabilize" && j.payload && j.payload.overlay === item.id
    && (j.status === "queued" || j.status === "running"));
  return html`<${Field} label="防抖" hint=${`只處理片段用到的範圍，前後各多留 1 秒，處理好的影片會放進素材庫；畫面會稍微放大來裁掉晃動的黑邊。之後片段拉長超過多留的部分，要取消再重新勾選${
    keyLabel("edit.stabilize") ? `。按 ${keyLabel("edit.stabilize")} 只開不關，已防抖的片段按了不變` : ""}`}>
    <${Toggle} checked=${isStabilized(media) || rendering} disabled=${rendering}
      label=${rendering ? "防抖處理中" : "防抖"} onChange=${() => stabilizeClip(item.id, "overlay")} />
    <${StabilizeSettings} current=${isStabilized(media) ? media.source.settings || {} : null}
      zoom=${isStabilized(media) ? media.source.zoom : null} disabled=${rendering}
      onApply=${(settings) => stabilizeClip(item.id, "overlay", settings)} />
  <//>`;
}

// Colour key (GR-09): pixels near the chosen colour turn transparent, for a clip shot on a green or blue screen.
// 滿版 shrunk to leave room for captions below (fullFit), with the colour around it (fullBg): found on each slide's
// edges when turned on, or picked with the swatch or the screen eyedropper.
function FullShrinkField({ project, items }) {
  const shrunk = items.filter((x) => fullFit(x) < 1);
  const lead = shrunk[0] || items[0];
  const fit = fullFit(lead) < 1 ? fullFit(lead) : SHRINK_FIT;
  const colors = new Set(shrunk.map((x) => x.fullBg || ""));
  const color = colors.size === 1 ? [...colors][0] : "";
  const many = items.length > 1;
  const save = (patchOf, label, list = shrunk) => list.length
    && ops(list.map((x) => ({ op: "overlay.update", id: x.id, patch: patchOf(x) })), { label });
  const detect = async (list) => {
    const media = project.media || {};
    const found = await Promise.all(list.map((x) => mediaBackdrop(project.id, media[x.mediaId]).catch((err) => {
      console.warn("偵測投影片底色失敗", x.id, err);
      return null;
    })));
    const missed = found.filter((c) => !c).length;
    if (missed) toast(`${missed} 段偵測不到底色，請用色塊或滴管挑選`, { level: "warn", duration: 4000 });
    return new Map(list.map((x, i) => [x.id, found[i]]));
  };
  const turn = async (on) => {
    if (!on) return save(() => ({ fullFit: 1 }), many ? `${shrunk.length} 段取消滿版縮小` : "取消滿版縮小");
    const need = items.filter((x) => !x.fullBg);
    const found = need.length ? await detect(need) : new Map();
    return save((x) => ({ fullFit: fit, ...(found.get(x.id) ? { fullBg: found.get(x.id) } : {}) }),
      many ? `${items.length} 段滿版縮小留字幕位置` : "滿版縮小留字幕位置", items);
  };
  const redetect = async () => {
    const found = await detect(shrunk);
    return save((x) => (found.get(x.id) ? { fullBg: found.get(x.id) } : {}), "偵測滿版底色");
  };
  const eyedrop = async () => {
    try {
      const c = await pickScreenColor();
      if (c) save(() => ({ fullBg: c }), "滴管挑選滿版底色");
    } catch (err) {
      toast(`滴管無法使用：${err.message || err}`, { level: "error" });
    }
  };
  const pct = (v) => `${Math.round(v * 100)}%`;
  const partial = shrunk.length && shrunk.length < items.length ? "（部分開啟）" : "";
  return html`<${Toggle} checked=${shrunk.length === items.length} label=${`縮小留字幕位置${partial}`}
      hint=${shrunk.length ? "投影片等比縮小、貼齊畫面上緣、左右置中，下面留給字幕；旁邊的空位填底色"
        : "講者的簡報下方沒留字幕空間時用：投影片等比縮小、貼齊上緣，下面留給字幕，空位自動填投影片的底色"}
      onChange=${turn} />
    ${shrunk.length > 0 && html`<${Field} label="縮小比例" hint="畫面寬度的百分比；86% 在 1080p 下方約留 150 像素給字幕">
        <${Slider} value=${fit} min=${0.5} max=${0.99} step=${0.01} format=${pct}
          onCommit=${(v) => save(() => ({ fullFit: round(v, 2) }), "滿版縮小比例")} />
      <//>
      <${Field} label="底色" hint=${`投影片以外的空位填這個顏色；開啟時自動偵測投影片邊緣最多的顏色${many ? "，每段各自偵測" : ""}；也可以點色塊或用滴管在畫面上吸色`}>
        <div class="row">
          <label class="route-color" style=${`--route:${color || "#000000"}`} title="底色">
            <input type="color" value=${color || "#000000"} onChange=${(e) => save(() => ({ fullBg: e.currentTarget.value }), "滿版底色")} />
          </label>
          <span class="mono dim">${color || (colors.size > 1 ? "各段不同" : "未設定（透出下層畫面）")}</span>
          <span class="grow"></span>
          <${Button} size="sm" kind="ghost" icon="scan" onClick=${redetect} title="重新偵測投影片邊緣的顏色">偵測<//>
          ${canPickScreen && html`<${Button} size="sm" kind="ghost" icon="crosshair" onClick=${eyedrop}
            title="在螢幕任何地方點一下吸取顏色，按 Esc 取消">滴管<//>`}
        </div>
      <//>`}`;
}

// The upper-track clip's own colour grade: only its picture, before it is sized, cropped and keyed, so other
// tracks, cards and the logo stay as they are. The automatic white balance reads the frame at the playhead while
// it is on this clip, else the clip's middle.
function OverlayGradeSection({ item, video }) {
  const start = Number(item.start || 0);
  const len = Number(item.length || 0);
  const probe = () => {
    const t = clock.time - start;
    return { overlay: item.id, t: t >= 0 && t < len ? t : len / 2 };
  };
  return html`<${Section} title="調色" icon="palette" collapsible defaultOpen=${false} id="overlay-grade"
      actions=${!isNeutral(item.grade) && html`<${Badge} tone="blue">已調色<//>`}>
    <${GradeEditor} id=${item.id} saved=${fullGrade(item.grade)} probe=${probe}
      onSave=${(grade, label) => ops([{ op: "overlay.update", id: item.id, patch: { grade } }], { label: `片段${label}` })} />
    <p class="insp-hint"><${Icon} name="info" size=${14} /><span>只改這個片段自己的畫面（先調色再縮放、裁剪、去背），不影響其他軌道、字卡與 Logo。</span></p>
    ${video && html`<${Field} label="多機位色調" hint="B 機、C 機跟主機位顏色不一樣時，量測同一時刻的畫面對齊白平衡，看過並排圖才寫入">
      <${CamColorButton} ids=${[item.id]} />
    <//>`}
  <//>`;
}

export function ChromaField({ chroma, update }) {
  const c = { ...DEFAULT_CHROMA, ...chroma };
  const save = (patch, label) => update({ chroma: { ...c, ...patch } }, label);
  const pct = (v) => `${Math.round(v * 100)}%`;
  return html`<${Field} label="去背（綠幕）" hint="把接近指定顏色的部分變透明；預覽是近似效果，邊緣以匯出為準">
      <${Toggle} checked=${c.on} label=${c.on ? "已開啟" : "關閉"} onChange=${(on) => save({ on }, on ? "開啟去背" : "關閉去背")} />
    <//>
    ${c.on && html`<${Field} label="去背顏色" hint="點色塊挑選要去掉的顏色，綠幕用綠色，藍幕用藍色">
      <div class="row">
        <label class="route-color" style=${`--route:${c.color}`} title="去背顏色">
          <input type="color" value=${c.color} onChange=${(e) => save({ color: e.currentTarget.value }, "去背顏色")} />
        </label>
        <span class="mono dim">${c.color}</span>
        <span class="grow"></span>
        <${Button} size="sm" kind="ghost" onClick=${() => save({ color: "#00ff00" }, "去背顏色")}>綠幕<//>
        <${Button} size="sm" kind="ghost" onClick=${() => save({ color: "#0000ff" }, "去背顏色")}>藍幕<//>
      </div>
    <//>
    <div class="row-2">
      <${Field} label="容許範圍" hint="越大去掉越多相近的顏色">
        <${Slider} value=${c.similarity} min=${0.01} max=${0.6} step=${0.01} format=${pct}
          onCommit=${(v) => save({ similarity: round(v, 2) }, "去背容許範圍")} />
      <//>
      <${Field} label="邊緣柔化" hint="0 是硬邊，越大邊緣越柔">
        <${Slider} value=${c.blend} min=${0} max=${0.5} step=${0.01} format=${pct}
          onCommit=${(v) => save({ blend: round(v, 2) }, "去背邊緣柔化")} />
      <//>
    </div>`}`;
}

function VoiceField({ project, cap }) {
  const jobs = useStore((s) => s.jobs);
  const cast = project.cast || [];
  const state = voiceState(project, cap, jobs);
  const info = VOICE_STATES[state];
  const clip = voiceClip(project, cap.id);
  const clipLen = clip ? audioLength(clip, (project.media || {})[clip.mediaId]) : 0;
  const over = clipLen - (cap.end - cap.start);
  const fitEnd = clip ? voiceEnd(project, cap, clipLen) : cap.end;
  const options = [{ value: null, label: "未指定" }, ...cast.map((m) => ({ value: m.id, label: m.name || "未命名" }))];
  const canRun = ["none", "stale", "ready"].includes(state);
  const span = voiceSpan(project, cap.id);
  const at = span ? span.findIndex((c) => c.id === cap.id) + 1 : 0;
  return html`<${Field} label="人物與配音" hint=${span
    ? "這句和前後幾句連成一段配音：重新生成會整段一起念，字幕時間跟著配音調整"
    : "配音放在這句字幕的開始時間；字幕或人物改了之後可以重新生成；多選幾句字幕可以連成一段配音"}>
    <div class="combo-row">
      <${Select} value=${cap.speaker || null} options=${options} title="誰說這句話"
        onChange=${(speaker) => updateCaption(cap.id, { speaker }, "字幕人物")} />
      <${Button} size="sm" kind="ghost" icon="users" onClick=${openCastDialog} title="新增人物、挑選聲音">人物表<//>
    </div>
    <div class="voice-row voice-status">
      <${Badge} tone=${info.tone}>${info.label}<//>
      ${clip && html`<button type="button" class="voice-clip" title="選取這句的配音音軌"
        onClick=${() => setState({ editSel: { type: "audio", id: clip.id } })}>
        ${span ? `整段配音第 ${at}／${span.length} 句，共 ${fmtSeconds(clipLen, 1)}`
          : html`配音 ${fmtSeconds(clipLen, 1)}${over > 0.3 ? html`<span class="warn-text">，比字幕長 ${fmtSeconds(over, 1)}</span>` : ""}`}</button>`}
      <span class="grow"></span>
      <${Button} size="sm" icon="mic" disabled=${!canRun} onClick=${() => generateVoices([cap.id])}>
        ${span ? "重新生成整段" : state === "ready" || state === "stale" ? "重新生成" : "生成配音"}<//>
    </div>
    ${cap.speaker && html`<div class="voice-row">
      <span class="dim">念法</span>
      <${DraftText} class="grow" value=${cap.say || ""} maxlength="500" placeholder="和字幕相同"
        title="配音改念這段文字，字幕不變：英文、數字、專有名詞的讀音，或加標點控制停頓"
        onCommit=${(v) => updateCaption(cap.id, { say: v.trim() || null }, "配音念法")} />
    </div>`}
    <${VoiceRepair} project=${project} cap=${cap} busy=${state === "queued"} />
    ${over > 0.05 && !span && html`<div class="voice-row">
      <${Button} size="sm" kind="ghost" icon="arrow-right" disabled=${fitEnd <= cap.end + 1e-3}
        title=${fitEnd <= cap.end + 1e-3 ? "下一句字幕緊接在後，字幕無法再延長"
          : `字幕結尾延長到 ${fmtSeconds(fitEnd, 2)}${fitEnd < cap.start + clipLen - 1e-3 ? "（到下一句字幕開頭為止）" : ""}`}
        onClick=${() => updateCaption(cap.id, { end: fitEnd }, "字幕對齊配音長度")}>對齊配音長度<//>
    </div>`}
  <//>`;
}

function ShotField({ project, cap }) {
  const shots = project.shots || [];
  const clips = buildSequence(project);
  const under = clips[clipIndexAt(clips, cap.start)];
  const options = [
    { value: null, label: "不綁定" },
    ...shots.map((s, i) => ({ value: s.id, label: `${shotLabel(s, i)}${under && under.shot.id === s.id ? "（字幕開頭所在）" : ""}` })),
  ];
  const bind = (shot) => ops([{ op: "caption.update", id: cap.id, patch: { shot } }],
    { label: shot ? "綁定鏡頭" : "解除綁定鏡頭" });
  return html`<${Field} label="對應鏡頭" hint="綁定後分鏡卡會顯示這句字幕，兩邊改文字會同步；時間與長度不受影響，一個鏡頭可以綁定多句">
    <${Select} value=${cap.shot || null} options=${options} title="這句字幕顯示在哪個分鏡" onChange=${bind} />
  <//>`;
}

// The caption style choices: the project default (null), then every style of the project.
function styleOptions(project) {
  const def = styleById(project, defaultStyleId(project));
  return [
    { value: null, label: `專案預設（${def ? def.name : "內建樣式"}）` },
    ...(project.captionStyles || []).map((s) => ({ value: s.id, label: s.name || "未命名" })),
  ];
}

function StyleField({ project, cap }) {
  const legacy = useStore((s) => legacySize(s.settings));
  const def = styleById(project, defaultStyleId(project));
  const own = styleById(project, cap.style) ? cap.style : null;
  const style = resolveStyle(project, cap, legacy);
  const options = styleOptions(project);
  const edit = () => openCaptionStyleDialog({ styleId: style.id, text: cap.text || "", row: cap.position || "bottom" });
  return html`<${Field} label="字幕樣式" hint="改樣式會更新所有用這個樣式的字幕">
    <div class="combo-row">
      <${Select} value=${own} options=${options} title="這句字幕用的樣式"
        onChange=${(id) => updateCaption(cap.id, { style: id }, "字幕樣式")} />
      <${Button} size="sm" kind="ghost" icon="palette" onClick=${edit} title="外框、陰影、字型、顏色與樣式庫">編輯樣式<//>
    </div>
    <div class="row">
      <${Button} size="sm" icon="layers" title="設為專案預設，並讓每句字幕都改用這個樣式"
        onClick=${() => ops(useForAllOps(project, style.id), { label: "全部字幕套用同一樣式" })}>全部字幕套用此樣式<//>
      ${own && own !== (def && def.id) && html`<${Button} size="sm" icon="check" title="沒有指定樣式的字幕都用這個"
        onClick=${() => ops(setDefaultOps(own), { label: "設定專案預設字幕樣式" })}>設為專案預設<//>`}
    </div>
  <//>`;
}

function PositionField({ project, cap }) {
  const legacy = useStore((s) => legacySize(s.settings));
  const scope = useStore(dragScope);
  const style = resolveStyle(project, cap, legacy);
  const moved = cap.x != null && cap.y != null;
  const pinned = !moved && style.x != null && style.y != null;
  return html`<${Field} label="位置" hint="在預覽畫面按住字幕拖曳，可以移到任何位置">
    <${Segmented} value=${cap.position || "bottom"} options=${POSITIONS} disabled=${moved || pinned}
      onChange=${(position) => updateCaption(cap.id, { position }, "字幕位置")} />
    ${moved && html`<div class="row">
      <span class="insp-hint dim">這句已拖曳到自訂位置</span>
      <span class="grow"></span>
      <${Button} size="sm" kind="ghost" icon="undo" onClick=${() => updateCaption(cap.id, { x: null, y: null }, "重設字幕位置")}>
        重設位置<//>
    </div>`}
    ${pinned && html`<span class="insp-hint dim">跟著樣式「${style.name}」的拖曳位置；在編輯樣式可以回到上中下位置</span>`}
    <div class="row">
      <span class="insp-hint dim">拖曳範圍</span>
      <${Segmented} size="sm" value=${scope} options=${DRAG_SCOPES} onChange=${setDragScope} />
    </div>
  <//>`;
}

// The caption's text box saves itself like DraftText. The split key (Alt+Enter) cuts the line at the text cursor:
// the words after it become the next caption from the playhead on, and the panel moves to it (lib/caption-split.js).
// The merge key (Ctrl+Enter) puts the box's words on the end of the previous caption and the panel moves there;
// the move key (Alt+Shift+Enter) puts the words after the cursor on the front of the next caption, cut at the playhead,
// and Ctrl+Shift+Enter puts the words before it on the end of the previous caption, cut there too.
// After any of them the box lets go of focus; a key that gets refused keeps it so the cursor can be moved.
// Esc lets go of it too, as in every field of this panel (views/edit.js), so 1 into here and Esc out need no mouse.
function CaptionText({ project, cap }) {
  const [draft, change, flush, drop] = useDraft(cap.text || "",
    (v) => updateCaption(cap.id, { text: v }, "修改字幕", `caption-text:${cap.id}`));
  const onKeyDown = (e) => {
    if (e.isComposing) return;
    const kind = ["edit.splitCaptionText", "edit.mergeCaptionText", "edit.moveCaptionTail", "edit.moveCaptionHead"]
      .find((id) => isTextKey(e, id));
    if (!kind) return;
    e.preventDefault();
    const el = e.currentTarget;
    const [from, to] = [el.selectionStart, el.selectionEnd];
    const got = kind === "edit.mergeCaptionText" ? mergeTextTarget(project, cap, el.value)
      : kind === "edit.moveCaptionTail" ? moveTailTarget(project, cap, el.value, from, to, clock.time)
        : kind === "edit.moveCaptionHead" ? moveHeadTarget(project, cap, el.value, from, to, clock.time)
          : splitTextTarget(cap, el.value, from, to, clock.time, newId("c"));
    if (got.error) {
      toast(got.error, { level: "warn", id: "caption-split" });
      return;
    }
    drop(); // the ops save this caption's text; the pending draft would write the whole line back
    releaseFocus(); // leave the box as a timeline click does, so the next Space plays instead of typing
    const label = { "edit.mergeCaptionText": "合併到上一句", "edit.moveCaptionTail": "文字移到下一句開頭",
      "edit.moveCaptionHead": "文字移到上一句結尾" }[kind] || "拆成下一句";
    ops(got.ops, { label }).then((res) => {
      if (res && got.id !== cap.id && kind !== "edit.moveCaptionTail") setState({ editSel: { type: "caption", id: got.id } });
    });
  };
  return html`<${TextArea} class="insp-cap-text" rows=${3} autosize value=${draft} maxlength="2000" onChange=${change}
    onBlur=${flush} onKeyDown=${onKeyDown} />`;
}

function CaptionPanel({ project, cap }) {
  const len = cap.end - cap.start;
  const text = (cap.text || "").trim();
  const extend = extendTarget(project, cap.id);
  const splitKey = keyLabel("edit.splitCaptionText");
  const mergeKey = keyLabel("edit.mergeCaptionText");
  const moveKey = keyLabel("edit.moveCaptionTail");
  const headKey = keyLabel("edit.moveCaptionHead");
  const glossaryText = useStore((s) => s.settings && s.settings.glossary);
  const glossary = useMemo(() => parseGlossary(glossaryText), [glossaryText]);
  const typos = glossary.length ? glossaryHits(cap.text, glossary) : [];
  const remove = () => {
    closePanel();
    ops([{ op: "caption.delete", id: cap.id }], { label: "刪除字幕" });
  };
  return html`<div class="insp-shot">
    <${Head} icon="captions" title=${text || "（空白字幕）"}
      sub=${html`${fmtSeconds(cap.start, 2)} 到 ${fmtSeconds(cap.end, 2)}<i></i>長 ${fmtSeconds(len, 2)}`} />
    <div class="insp-scroll">
      <${Field} label="字幕文字" hint=${cap.title ? "標題字卡：會燒進匯出的影片，不會寫進 SRT 字幕檔；改顏色按下方「編輯樣式」"
        : `可以換行；Esc 回到時間軸繼續用剪輯快捷鍵；${splitKey ? `${splitKey} 把游標後面的文字拆成下一句（切在播放頭）；` : ""}${moveKey ? `${moveKey} 把游標後面的文字移到下一句開頭（切在播放頭）；` : ""}${headKey ? `${headKey} 把游標前面的文字移到上一句結尾（切在播放頭）；` : ""}${mergeKey ? `${mergeKey} 把這句合併到上一句結尾；` : ""}空白字幕不會出現在預覽與匯出`}>
        <${CaptionText} project=${project} cap=${cap} />
      <//>
      ${typos.length > 0 && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
        <span class="note-text">可能的錯字（比對設定的字幕用語詞庫）：${hitText(typos)}</span>
        <${Button} size="sm" onClick=${() => updateCaption(cap.id, { text: fixHits(cap.text, typos) }, "改正字幕錯字")}>全部改正<//>
      </div>`}
      ${tooLong(cap) && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
        <span class="note-text">字幕偏長：${readChars(cap.text)} 字只顯示 ${fmtSeconds(len, 1)}，以每秒 ${DEFAULT_RATE} 字算最多 ${maxChars(cap)} 字</span>
        <${Button} size="sm" onClick=${() => openCaptionCondense(cap.id)}>濃縮…<//>
      </div>`}
      <${VoiceField} project=${project} cap=${cap} />
      <${ShotField} project=${project} cap=${cap} />
      <div class="row-2">
        <${Field} label="開始">
          <${Seconds} value=${cap.start} max=${cap.end - MIN_LEN} onCommit=${(v) => updateCaption(cap.id, { start: v }, "調整字幕時間")} />
        <//>
        <${Field} label="結束">
          <${Seconds} value=${cap.end} min=${cap.start + MIN_LEN} onCommit=${(v) => updateCaption(cap.id, { end: v }, "調整字幕時間")} />
        <//>
      </div>
      <${StyleField} project=${project} cap=${cap} />
      <${PositionField} project=${project} cap=${cap} />
      <div class="row">
        <${Button} size="sm" icon="skip-back" onClick=${() => seekShown(cap.start)}>跳到這裡<//>
        <${Button} size="sm" icon="arrow-right" title="保留長度，把開頭對齊目前播放頭"
          onClick=${() => {
            const start = round(clock.time, 3);
            updateCaption(cap.id, { start, end: round(start + len, 3) }, "移動字幕");
          }}>移到播放頭<//>
        <${Button} size="sm" icon="skip-forward" disabled=${!!extend.error}
          title=${extend.error || `結尾${extend.shortened ? "縮到" : "延長到"}同一列下一句的開頭${keyHint("edit.extendCaption")}`}
          onClick=${() => extendCaption(project, null, { type: "caption", id: cap.id })}>延長到下一句<//>
      </div>
    </div>
    <div class="insp-foot">
      <span class="insp-hint dim">${clipKeysHint("刪除")}</span>
      <span class="grow"></span>
      <${Button} kind="danger" icon="trash" onClick=${remove}>刪除字幕<//>
    </div>
  </div>`;
}

// Audio clips selected together on the timeline: one volume for all of them, from a slider or the same choices
// as the import dialog. The level is absolute (+6dB is the file's own level raised 6 dB), so a clip's volume
// keyframes would fight it and are dropped; one Ctrl+Z undoes the lot. The slider starts at the selected clip's level.
function AudioBatchPanel({ project, items, anchor }) {
  const keyed = items.filter((a) => hasKeys(a, "volume")).length;
  const volumeOff = (a) => (a.keyframes || []).map(({ volume, ...k }) => k).filter((k) => Object.keys(k).some((f) => f !== "t"));
  const setVolume = (gain, label) => ops(items.map((a) => ({
    op: "audio.update", id: a.id,
    patch: { volume: gain, ...(hasKeys(a, "volume") ? { keyframes: volumeOff(a) } : {}) },
  })), { label: `${items.length} 段音訊${label}` });
  const apply = (db) => setVolume(Math.min(4, dbToGain(db)), `改成 ${db > 0 ? "+" : ""}${db}dB`);
  const pct = (v) => `${Math.round(v * 100)}%`;
  const vol = (a) => Number(valueAt(a, "volume", 0, 1));
  const lead = items.find((a) => a.id === anchor) || items[0];
  const differ = new Set(items.map((a) => round(vol(a), 2))).size > 1;
  return html`<div class="insp-shot">
    <${Head} icon="music" title=${`已選 ${items.length} 段音訊`} sub="在時間軸空白處拖曳框選，Ctrl+點擊逐一加選或取消，Shift+點擊選取同一軌中間的片段" />
    <div class="insp-scroll">
      <${Field} label="標籤顏色" hint="選取的每一段都設成這個顏色，時間軸上整段染色">
        <${ColorSwatches} value=${items.every((a) => (a.color ?? null) === (items[0].color ?? null)) ? items[0].color ?? null : undefined}
          onChange=${(color) => ops(items.map((a) => ({ op: "audio.update", id: a.id, patch: { color } })),
            { label: `${items.length} 段音訊修改標籤顏色` })} />
      <//>
      <${Field} label=${differ ? "音量（各段不同）" : "音量"} hint="放開滑鼠後，選取的每一段都設成這個音量；100% 是原始音量，最高 400%；預覽播放最高只到 100%">
        <${Slider} value=${vol(lead)} min=${0} max=${4} step=${0.01} format=${pct}
          onCommit=${(v) => setVolume(round(v, 2), `音量改成 ${pct(v)}`)} />
      <//>
      <${Field} label="快速選項" hint="以原始檔音量為準，選項與匯入時相同；之後仍可逐段調整">
        <div class="gain-choices">
          ${GAIN_CHOICES.map(([db, label, hint]) => html`<${Button} key=${db} onClick=${() => apply(db)}>
            <b>${label}</b><span class="gain-hint">${hint}</span>
          <//>`)}
        </div>
      <//>
      ${keyed > 0 && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
        <span class="note-text">其中 ${keyed} 段有音量關鍵幀，套用後會清除音量關鍵幀（${undoKeyText()}可還原）。</span></div>`}
      <ul class="batch-list">${items.map((a) => html`<li key=${a.id}>${a.name || (audioMedia(project, a) || {}).name || "音訊"}<span class="dim">
        ${Math.round(Number(valueAt(a, "volume", 0, 1)) * 100)}%${hasKeys(a, "volume") ? "（有關鍵幀）" : ""}</span></li>`)}</ul>
      <${Button} size="sm" onClick=${() => setState({ audioSel: null })}>取消多選<//>
    </div>
  </div>`;
}

// Upper-track clips picked together share one speed, place, size and opacity: each field sets the same value on
// every clip (the place buttons work out each clip's own corner from its size), in one undo step. A clip with keys
// on a field it sets loses those keys, as an audio set's volume does. Pictures have no speed and skip it.
const BATCH_FIELDS = ["x", "y", "w", "opacity"];
const keysWithout = (x, fields) => (x.keyframes || [])
  .map((k) => Object.fromEntries(Object.entries(k).filter(([f]) => !fields.includes(f))))
  .filter((k) => Object.keys(k).some((f) => f !== "t"));

function OverlayBatchFields({ project, items, anchor }) {
  const fw = Number(project.settings.width);
  const fh = Number(project.settings.height);
  const mediaOf = (x) => (project.media || {})[x.mediaId];
  const videos = items.filter((x) => (mediaOf(x) || {}).kind === "video");
  const lead = items.find((x) => x.id === anchor) || items[0];
  const at = (x, f, fallback) => Number(valueAt(x, f, 0, fallback));
  const differ = (f, fallback) => new Set(items.map((x) => round(at(x, f, fallback), 4))).size > 1;
  const label = (text, f, fallback) => (differ(f, fallback) ? `${text}（各段不同）` : text);
  const keyed = items.filter((x) => BATCH_FIELDS.some((f) => hasKeys(x, f))).length;
  const pct = (v) => `${Math.round(v * 100)}%`;
  // values(x) gives the patch for clip x
  const apply = (values, what) => ops(items.map((x) => {
    const patch = values(x);
    const fields = Object.keys(patch);
    return { op: "overlay.update", id: x.id,
      patch: { ...patch, ...(fields.some((f) => hasKeys(x, f)) ? { keyframes: keysWithout(x, fields) } : {}) } };
  }), { label: `${items.length} 個片段${what}` });
  const wOf = (x) => at(x, "w", 0.35);
  const hOf = (x) => overlayHeight({ ...x, w: wOf(x) }, mediaOf(x), fw, fh);
  const mx = 0.03;
  const my = (0.03 * fw) / fh;
  const spots = [
    ["滿版", (x) => fitFrame(mediaOf(x), fw, fh)],
    ["填滿", (x) => fillFrame(mediaOf(x), fw, fh)],
    ["左上", () => ({ x: mx, y: my })],
    ["右上", (x) => ({ x: 1 - wOf(x) - mx, y: my })],
    ["置中", (x) => ({ x: (1 - wOf(x)) / 2, y: (1 - hOf(x)) / 2 })],
    ["左下", (x) => ({ x: mx, y: 1 - hOf(x) - my })],
    ["右下", (x) => ({ x: 1 - wOf(x) - mx, y: 1 - hOf(x) - my })],
  ];
  const place = (spot) => apply((x) => {
    const s = spot(x);
    return { x: round(clamp(s.x, -4, 4), 4), y: round(clamp(s.y, -4, 4), 4), ...(s.w ? { w: s.w } : {}) };
  }, "位置");
  const speeds = new Set(videos.map((x) => clipSpeed(x, "video")));
  const speed = speeds.size === 1 ? [...speeds][0] : null;
  const changeSpeed = async (v) => {
    const changes = videos.filter((x) => clipSpeed(x, "video") !== v)
      .map((x) => ({ id: x.id, ...overlaySpeedPatch(project, x, mediaOf(x), v) }));
    if (!changes.length) return;
    const done = await ops(changes.map(({ id, patch }) => ({ op: "overlay.update", id, patch })),
      { label: `${changes.length} 個片段改成 ${v}x` });
    const cut = changes.filter((c) => c.cut).length;
    if (done && cut) toast(`其中 ${cut} 段放慢後碰到同一軌下一個片段或素材結尾，長度停在放得下的位置`, { level: "warn", duration: 4000 });
  };
  const x0 = at(lead, "x", 0);
  const y0 = at(lead, "y", 0);
  const w0 = wOf(lead);
  return html`
    ${videos.length > 0 && html`<${Field} label=${`速度${keyHint("edit.speed")}`}
      hint=${`影片片段改成同一個速度，長度跟著改，放慢時碰到同一軌下一個片段就停住${videos.length < items.length ? `；${items.length - videos.length} 張圖片沒有速度，會略過` : ""}`}>
      <${Select} class="insp-speed" value=${speed} options=${speedOptions(speed ?? 1)} placeholder="各段不同" onChange=${changeSpeed} />
    <//>`}
    <${Toggle} checked=${items.every((x) => x.full)}
      label=${`滿版${items.some((x) => x.full) && !items.every((x) => x.full) ? "（部分開啟）" : ""}${keyHint("edit.overlayFull")}`}
      hint="每段整張素材放滿畫框，保留各自的位置、大小、裁剪與旋轉，關掉就回到原本的樣子"
      onChange=${(on) => ops(items.map((x) => ({ op: "overlay.update", id: x.id, patch: { full: on } })),
        { label: `${items.length} 個片段${on ? "開啟" : "關閉"}滿版` })} />
    ${items.some((x) => x.full) && html`<${FullShrinkField} project=${project} items=${items.filter((x) => x.full)} />`}
    <${Field} label="位置" hint="每段依自己的大小放到同一個角落；滿版、填滿也會改大小">
      <div class="row">
        ${spots.map(([text, spot]) => html`<${Button} size="sm" kind="ghost" onClick=${() => place(spot)}>${text}<//>`)}
      </div>
    <//>
    <div class="row-2">
      <${Field} label=${label("水平", "x", 0)}>
        <${Slider} value=${x0} min=${Math.min(-1, x0)} max=${Math.max(1, x0)} step=${0.005} format=${pct}
          onCommit=${(v) => apply(() => ({ x: round(v, 4) }), "位置")} />
      <//>
      <${Field} label=${label("垂直", "y", 0)}>
        <${Slider} value=${y0} min=${Math.min(-1, y0)} max=${Math.max(1, y0)} step=${0.005} format=${pct}
          onCommit=${(v) => apply(() => ({ y: round(v, 4) }), "位置")} />
      <//>
    </div>
    <${Field} label=${label("大小", "w", 0.35)} hint="畫面寬度的百分比，高度依各自素材比例">
      <${Slider} value=${w0} min=${0.05} max=${Math.max(2, w0)} step=${0.01} format=${pct}
        onCommit=${(v) => apply(() => ({ w: round(v, 4) }), "大小")} />
    <//>
    <${Field} label=${label("不透明度", "opacity", 1)}>
      <${Slider} value=${at(lead, "opacity", 1)} min=${0} max=${1} step=${0.01} format=${pct}
        onCommit=${(v) => apply(() => ({ opacity: round(v, 2) }), "不透明度")} />
    <//>
    ${keyed > 0 && html`<div class="note note-warn"><${Icon} name="alert" size=${15} />
      <span class="note-text">其中 ${keyed} 段有位置、大小或不透明度關鍵幀，改哪一項就清除那一項的關鍵幀（${undoKeyText()}可還原）。</span></div>`}`;
}

// Upper-track clips or adjustment layers Ctrl or Shift+clicked together: what is in the set, and the keys
// that act on all of it (Delete, Shift+Delete, V), each one undo step. Upper-track clips also share speed,
// place, size and opacity (OverlayBatchFields); adjustment layers have only their grade, not shared yet.
// The keys that act on a whole set picked together, as the hint at the top of a batch panel.
const batchKeys = () => [[keyLabel("edit.delete"), "一起刪除"], [keyLabel("edit.rippleDelete"), "漣漪刪除"],
  [keyLabel("edit.toggleEnabled"), "一起停用或啟用"]].filter(([k]) => k).map(([k, v]) => `${k} ${v}`).join("，");

function ClipBatchPanel({ project, type, items, anchor }) {
  const adjust = type === "adjust";
  const what = adjust ? "個調整圖層" : "個片段";
  const off = adjust ? "hidden" : "disabled";
  const name = (x) => (adjust ? x.name || "調整圖層" : x.name || ((project.media || {})[x.mediaId] || {}).name || "片段");
  const keys = batchKeys();
  const videoIds = adjust ? [] : items.filter((x) => (((project.media || {})[x.mediaId] || {}).kind === "video")).map((x) => x.id);
  const stills = adjust ? 0 : items.filter((x) => isStillOverlay(project, x)).length;
  const videoEnd = useMemo(() => (stills ? sequenceDuration(buildSequence(project)) : 0), [project, stills > 0]);
  const extendable = stills ? overlayExtendMany(project, items.map((x) => x.id), videoEnd) : [];
  return html`<div class="insp-shot">
    <${Head} icon=${adjust ? "palette" : "layers"} title=${`已選 ${items.length} ${what}`}
      sub=${`Ctrl+點擊逐一加選或取消，Shift+點擊選取同一軌中間的${adjust ? "調整圖層" : "片段"}`} />
    <div class="insp-scroll">
      ${keys && html`<p class="insp-hint dim">${keys}，${undoKeyText()}一次還原。</p>`}
      ${!adjust && html`<${OverlayBatchFields} project=${project} items=${items} anchor=${anchor} />`}
      ${!adjust && videoIds.length > 0 && html`<${Field} label="多機位色調" hint="量測這幾段跟同一時刻主層鏡頭的白平衡差，看過並排圖才寫入">
        <${CamColorButton} ids=${videoIds} />
      <//>`}
      <ul class="batch-list">${[...items].sort((a, b) => Number(a.start || 0) - Number(b.start || 0)).map((x) => html`<li key=${x.id}>
        ${name(x)}<span class="dim">${fmtSeconds(Number(x.start || 0), 2)} 開始${x[off] ? "，已停用" : ""}</span></li>`)}</ul>
      <div class="row">
        ${stills > 0 && html`<${Button} size="sm" icon="skip-forward" disabled=${!extendable.length}
          title=${extendable.length ? `其中的圖片、靜幀片段各自延長到同一軌下一段的開頭，後面沒有就到影片結尾，影片片段不動${keyHint("edit.extendCaption")}`
            : "選取的圖片都已經接到下一段或影片結尾"}
          onClick=${() => extendCaption(project, buildSequence(project), { type: "overlay", id: anchor })}
          >延長圖片${extendable.length ? `（${extendable.length} 段）` : ""}<//>`}
        <${Button} size="sm" onClick=${() => setState({ clipSel: null })}>取消多選<//>
      </div>
    </div>
  </div>`;
}

// Captions Ctrl or Shift+clicked together: what is in the set, one style for all of them, deleting them, and the
// keys that act on all of it; dragging one of them on the timeline moves them all (tl-tracks.js). Each is one undo step.
function CaptionBatchPanel({ project, items }) {
  const scope = useStore(dragScope);
  const own = (c) => (styleById(project, c.style) ? c.style : null);
  const looks = new Set(items.map(own));
  const options = styleOptions(project);
  const restyle = (id) => {
    const todo = items.filter((c) => own(c) !== id);
    if (todo.length) ops(todo.map((c) => ({ op: "caption.update", id: c.id, patch: { style: id } })), { label: `${todo.length} 句字幕改樣式` });
  };
  const remove = () => {
    closePanel();
    ops(items.map((c) => ({ op: "caption.delete", id: c.id })), { label: `刪除 ${items.length} 句字幕` });
  };
  const speakers = new Set(items.map((c) => c.speaker).filter(Boolean));
  const member = speakers.size === 1 ? castMember(project, [...speakers][0]) : null;
  const spanWhy = speakers.size > 1 ? "這幾句的人物不同，要同一個人物才能連成一段"
    : !member ? "先替其中一句指定人物" : !member.voice ? `人物「${member.name || "未命名"}」還沒有設定聲音` : "";
  const extendKey = keyLabel("edit.extendCaption");
  const keys = [batchKeys(), extendKey && `${extendKey} 一起接到下一句的開頭`, "在時間軸拖曳其中一句會一起移動時間"]
    .filter(Boolean).join("，");
  return html`<div class="insp-shot">
    <${Head} icon="captions" title=${`已選 ${items.length} 句字幕`} sub="Ctrl+點擊逐一加選或取消，Shift+點擊選取同一列中間的字幕" />
    <div class="insp-scroll">
      <p class="insp-hint dim">${keys}，${undoKeyText()}一次還原。</p>
      <${Field} label="字幕樣式" hint="這幾句一起改用同一個樣式；要改樣式本身的外觀，點單一句字幕再按「編輯樣式」">
        <${Select} value=${looks.size === 1 ? [...looks][0] : ""} options=${options} placeholder="各句不同"
          title="這幾句字幕用的樣式" onChange=${restyle} />
      <//>
      <${Field} label="連成一段配音" hint="從最早到最晚這幾句（中間沒選到的也算）用同一個人物一次念完，語氣與停頓連貫；第二句起的開始時間移到配音念到的位置">
        <div class="voice-row">
          ${spanWhy && html`<span class="dim">${spanWhy}</span>`}
          <span class="grow"></span>
          <${Button} size="sm" icon="mic" disabled=${!!spanWhy} onClick=${() => voiceSpanJob(project, items.map((c) => c.id))}>連成一段配音<//>
        </div>
      <//>
      <${Field} label="拖曳範圍" hint="在預覽畫面按住其中一句字幕拖曳時，哪些字幕移到那裡">
        <${Segmented} size="sm" value=${scope} options=${BATCH_DRAG_SCOPES} onChange=${setDragScope} />
      <//>
      <ul class="batch-list">${[...items].sort((a, b) => Number(a.start) - Number(b.start)).map((c) => html`<li key=${c.id}>
        <span class="batch-text">${(c.text || "").trim() || "（空白字幕）"}</span><span class="dim">${fmtSeconds(Number(c.start), 2)} 開始${c.disabled ? "，已停用" : ""}</span></li>`)}</ul>
      <${Button} size="sm" onClick=${() => setState({ clipSel: null })}>取消多選<//>
    </div>
    <div class="insp-foot">
      <span class="grow"></span>
      <${Button} kind="danger" icon="trash" onClick=${remove}>刪除 ${items.length} 句字幕<//>
    </div>
  </div>`;
}

export function EditProps({ project, sel }) {
  const together = useStore(multiAudio);
  const clips = useStore(multiClip);
  const mix = useStore(multiMix);
  if (mix && sel) return html`<aside class="inspector" aria-label="多種片段"><${MixPanel} project=${project} mix=${mix} sel=${sel} /></aside>`;
  if (clips && sel && sel.type === "caption") {
    const items = (project.captions || []).filter((c) => clips.includes(c.id));
    if (items.length > 1) {
      return html`<aside class="inspector" aria-label="多句字幕"><${CaptionBatchPanel} project=${project} items=${items} /></aside>`;
    }
  }
  if (clips && sel && (sel.type === "overlay" || sel.type === "adjust")) {
    const items = (project[sel.type === "overlay" ? "overlays" : "adjustments"] || []).filter((x) => clips.includes(x.id));
    if (items.length > 1) {
      return html`<aside class="inspector" aria-label=${sel.type === "overlay" ? "多個片段" : "多個調整圖層"}>
        <${ClipBatchPanel} project=${project} type=${sel.type} items=${items} anchor=${sel.id} /></aside>`;
    }
  }
  if (sel && sel.type === "audio") {
    const items = together ? (project.audio || []).filter((a) => together.includes(a.id)) : [];
    if (items.length > 1) return html`<aside class="inspector" aria-label="多段音訊"><${AudioBatchPanel} project=${project} items=${items} anchor=${sel.id} /></aside>`;
    const item = (project.audio || []).find((a) => a.id === sel.id);
    if (item) return html`<aside class="inspector" aria-label="音軌屬性"><${AudioPanel} project=${project} item=${item} /></aside>`;
  }
  if (sel && sel.type === "caption") {
    const cap = (project.captions || []).find((c) => c.id === sel.id);
    if (cap) return html`<aside class="inspector" aria-label="字幕屬性"><${CaptionPanel} project=${project} cap=${cap} /></aside>`;
  }
  if (sel && sel.type === "overlay") {
    const item = (project.overlays || []).find((o) => o.id === sel.id);
    if (item) return html`<aside class="inspector" aria-label="片段屬性"><${OverlayPanel} project=${project} item=${item} /></aside>`;
  }
  if (sel && sel.type === "adjust") {
    const item = (project.adjustments || []).find((j) => j.id === sel.id);
    if (item) return html`<aside class="inspector" aria-label="調整圖層屬性"><${GradePanel} project=${project} item=${item} /></aside>`;
  }
  return html`<${Inspector} />`;
}
