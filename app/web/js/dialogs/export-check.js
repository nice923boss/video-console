// Pre-export check in the export dialog: what the exported video would show wrong (shots without a picture,
// missing files, things past the end), plus captions that look misspelt against the settings word list. Read
// once when the dialog opens; it only warns, the export still runs. Flash frames (a picture showing for only a few
// frames where the picture switches) are listed apart, each one a link to its place on the timeline and a 略過.
import { html, useState, useEffect } from "../lib/h.js";
import { fetchFlashes, flashText, flashTime, flashTitle, skipFlash, startFlashReview, unskipAllFlashes } from "../lib/flash-frames.js";
import { Button } from "../components/ui.js";
import { api } from "../lib/api.js";
import { getState } from "../lib/store.js";
import { parseGlossary, glossaryHits } from "../lib/glossary.js";
import { Icon } from "../components/icons.js";

const SHOWN = 8;

function shots(numbers) {
  const list = numbers.slice(0, SHOWN).map((n) => `#${n}`).join("、");
  return numbers.length > SHOWN ? `${list} 等 ${numbers.length} 個` : list;
}

function files(names) {
  const list = names.slice(0, 3).join("、");
  return names.length > 3 ? `${list} 等 ${names.length} 個` : list;
}

export function exportWarnings(c) {
  const out = [];
  if (c.empty.length) out.push(`${c.empty.length} 個鏡頭還沒有畫面（${shots(c.empty)}），會以文字卡代替`);
  if (c.missing.length) out.push(`${c.missing.length} 個鏡頭的畫面檔案遺失（${shots(c.missing)}），會以文字卡代替`);
  if (c.disabled.length) out.push(`${c.disabled.length} 個鏡頭已停用（${shots(c.disabled)}），輸出時是黑畫面且沒有聲音`);
  const stale = c.eraseStale || []; // a server from before erase.py has no such list
  if (stale.length) out.push(`${stale.length} 個鏡頭的擦除框還沒擦除（${shots(stale)}），輸出時不會擦除；在鏡頭的「遮罩」按「擦除」或「重新擦除」`);
  if (c.missingAudio.length) out.push(`音軌檔案遺失：${files(c.missingAudio)}，輸出會少這些聲音`);
  if (c.missingOverlays.length) out.push(`子母畫面檔案遺失：${files(c.missingOverlays)}，輸出時略過`);
  if (c.audioPastEnd) out.push(`${c.audioPastEnd} 段音軌超過影片結尾，超出的部分會被裁掉`);
  if (c.captionsPastEnd) out.push(`${c.captionsPastEnd} 則字幕超過影片結尾，超出的部分不會出現`);
  if (c.videoHidden) out.push("鏡頭軌已隱藏，輸出的主畫面是黑色（子母畫面與字幕照常）");
  return out;
}

// Captions shown in the video whose text has a glossary hit (CP-12).
function typoWarning() {
  const { project, settings } = getState();
  const entries = parseGlossary(settings && settings.glossary);
  if (!entries.length || !project) return [];
  const n = (project.captions || []).filter((c) => (c.text || "").trim() && c.end > c.start && !c.disabled
    && glossaryHits(c.text, entries).length).length;
  return n ? [`${n} 則字幕可能有錯字（比對字幕用語詞庫），剪輯頁時間軸上有波浪底線標示`] : [];
}

const FLASHES_SHOWN = 8;

// close: closes the export dialog, before going to a flash on the timeline.
function FlashList({ flashes, close, onSkip, onUnskip }) {
  const shown = flashes.filter((f) => !f.ignored);
  const skipped = flashes.length - shown.length;
  if (!shown.length && !skipped) return null;
  const review = (key = null) => { close(null); startFlashReview(key); };
  if (!shown.length) {
    return html`<p class="dim exp-flash-skipped">已略過 ${skipped} 處閃幀提醒。
      <button type="button" class="exp-link" onClick=${onUnskip}>全部恢復提醒</button></p>`;
  }
  return html`<div class="note note-warn exp-check exp-flash">
    <${Icon} name="alert" size=${15} />
    <div class="note-text">
      <div class="exp-flash-head">
        <b>疑似閃幀 ${shown.length} 處</b>
        <span class="dim">切換畫面時有幾幀是別的畫面；確認是刻意的（例如跳幀效果）就按「略過」</span>
        <${Button} size="sm" icon="scissors" onClick=${() => review()}>逐一檢查<//>
      </div>
      <ul class="exp-flash-list">${shown.slice(0, FLASHES_SHOWN).map((f) => html`<li key=${f.key}>
        <button type="button" class="exp-link mono" title=${`${flashTitle(f)}\n點一下關閉這個視窗，到時間軸上這個位置`}
          onClick=${() => review(f.key)}>${flashTime(f.start)}</button>
        <span>${flashText(f)}</span>
        <button type="button" class="exp-link exp-flash-skip" title="這裡是刻意的，之後不再提醒" onClick=${() => onSkip(f.key)}>略過</button>
      </li>`)}</ul>
      ${shown.length > FLASHES_SHOWN && html`<p class="dim">還有 ${shown.length - FLASHES_SHOWN} 處，按「逐一檢查」一處處看</p>`}
      ${skipped > 0 && html`<p class="dim">已略過 ${skipped} 處。<button type="button" class="exp-link" onClick=${onUnskip}>全部恢復提醒</button></p>`}
    </div>
  </div>`;
}

export function ExportCheck({ pid, close }) {
  const [warnings, setWarnings] = useState(null);
  const [flashes, setFlashes] = useState([]);
  useEffect(() => {
    let alive = true;
    api.get(`/api/projects/${encodeURIComponent(pid)}/export-check`).then(
      (c) => {
        if (!alive) return;
        setWarnings([...exportWarnings(c), ...typoWarning()]);
        setFlashes(c.flashes || []); // a server from before flashframes.py has no such list
      },
      // The export itself reports the same problems, so a failed check only drops the list.
      () => alive && setWarnings(typoWarning()),
    );
    return () => { alive = false; };
  }, [pid]);
  // Read again from the server: a refused skip keeps its row, and an edit the skip set off (a covered shot's picture
  // shown again) can turn a flash into another one.
  const sync = () => fetchFlashes(pid).then(setFlashes, () => {});
  const onSkip = (key) => skipFlash(key).then(sync, sync);
  const onUnskip = () => unskipAllFlashes().then(sync, sync);
  const list = close && html`<${FlashList} flashes=${flashes} close=${close} onSkip=${onSkip} onUnskip=${onUnskip} />`;
  if (!warnings || !warnings.length) return list || null;
  return html`<div class="note note-warn exp-check">
    <${Icon} name="alert" size=${15} />
    <div class="note-text">
      <b>輸出前檢查</b>
      <ul>${warnings.map((w) => html`<li>${w}</li>`)}</ul>
    </div>
  </div>
  ${list}`;
}
