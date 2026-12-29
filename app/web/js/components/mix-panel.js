// Right-hand panel of the edit view while clips of several kinds are selected together (tl-mix-sel.js): how many of
// each, a list of them, and copy, turn off and delete for the lot.
import { html } from "../lib/h.js";
import { setState } from "../lib/store.js";
import { fmtTime, shotLabel } from "../lib/format.js";
import { buildSequence, audioMedia } from "../lib/sequence.js";
import { undoKeyText } from "../lib/keymap.js";
import { Button } from "./ui.js";
import { Icon } from "./icons.js";
import { KINDS, countText, mixOf } from "./tl-mix-sel.js";
import { copyItem } from "./tl-clipboard.js";
import { deleteSelection } from "./tl-menu.js";
import { toggleEnabled } from "./tl-commands.js";

const ICONS = { shot: "film", audio: "music", overlay: "layers", adjust: "sliders", caption: "captions" };

const nameOf = {
  shot: (project, x) => shotLabel(x, project.shots.indexOf(x)),
  audio: (project, x) => x.name || (audioMedia(project, x) || {}).name || "音訊片段",
  overlay: (project, x) => x.name || "上方畫面",
  adjust: (project, x) => x.name || "調整圖層",
  caption: (project, x) => (x.text || "").trim() || "（空白字幕）",
};

export function MixPanel({ project, mix, sel }) {
  const clips = buildSequence(project);
  const begins = (type, x) => (type === "shot" ? (clips.find((c) => c.shot === x) || {}).start : Number(x.start || 0));
  const rows = Object.keys(KINDS)
    .flatMap((type) => mixOf(project, mix, type).map((x) => ({ type, id: x.id, name: nameOf[type](project, x), start: begins(type, x) })))
    .sort((a, b) => (a.start ?? Infinity) - (b.start ?? Infinity));
  return html`<div class="insp-shot">
    <header class="insp-head">
      <div class="insp-icon"><${Icon} name="layers" size=${22} /></div>
      <div class="insp-title"><h2>已選 ${rows.length} 個片段</h2><span class="insp-sub">${countText(rows)}</span></div>
    </header>
    <div class="insp-scroll">
      <p class="insp-hint dim">複製後在播放頭貼上，彼此的時間差與所在軌道保持不變，也能貼到另一個專案。Ctrl+點擊加選或取消，${undoKeyText()}一次還原。</p>
      <ul class="batch-list">${rows.map((r) => html`<li key=${`${r.type}:${r.id}`}>
        <${Icon} name=${ICONS[r.type]} size=${13} /><span class="batch-text">${r.name}</span>
        <span class="dim">${r.start == null ? "不在序列" : fmtTime(r.start)}</span></li>`)}</ul>
      <${Button} size="sm" onClick=${() => setState({ mixSel: null, editSel: null })}>取消多選<//>
    </div>
    <div class="insp-foot">
      <${Button} icon="copy" onClick=${() => copyItem(project, clips, sel)}>複製<//>
      <${Button} icon="eye-off" onClick=${() => toggleEnabled(project, clips, sel)}>停用／啟用<//>
      <span class="grow"></span>
      <${Button} kind="danger" icon="trash" onClick=${() => deleteSelection(project, sel)}>刪除 ${rows.length} 個<//>
    </div>
  </div>`;
}
