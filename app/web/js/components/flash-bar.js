// The flash frame bar over the edit view (lib/flash-frames.js): goes through the places where a picture shows for only
// a few frames, one after another. ‹ › go to the previous and next, 略過 skips one meant so (a jump cut); the list is
// checked again after every edit, so a gap closed on the timeline drops out by itself. The ruler marks every one.
import { html, useEffect, useRef, useState } from "../lib/h.js";
import { getState, setState } from "../lib/store.js";
import { fetchFlashes, flashText, flashTime, flashTitle, goToFlash, skipFlash } from "../lib/flash-frames.js";
import { openExportDialog } from "../dialogs/export-dialog.js";
import { Button, IconButton } from "./ui.js";
import { Icon } from "./icons.js";

const RECHECK_MS = 250;

export function FlashBar({ project, request, onClose }) {
  const [list, setList] = useState(null); // every flash, skipped ones too
  const [cur, setCur] = useState(null); // key of the one gone to
  const curStart = useRef(0);
  const pid = project.id;

  // Checked again once each edit has landed on the server (the project's rev moves).
  useEffect(() => {
    let alive = true;
    const timer = setTimeout(() => fetchFlashes(pid).then((l) => alive && setList(l), () => alive && setList([])), list ? RECHECK_MS : 0);
    return () => { alive = false; clearTimeout(timer); };
  }, [pid, project.rev]);

  const shown = (list || []).filter((f) => !f.ignored);
  const at = shown.findIndex((f) => f.key === cur);
  const go = (f) => {
    if (!f) return;
    setCur(f.key);
    curStart.current = f.start;
    goToFlash(f);
  };

  // Each 逐一檢查 (a new request.n) goes to the flash asked for, or the first.
  const asked = useRef(0);
  useEffect(() => {
    if (!list || asked.current === request.n) return;
    asked.current = request.n;
    go(shown.find((f) => f.key === request.key) || shown[0]);
  }, [request.n, list]);

  // The one gone to was fixed or skipped: the next one on stands in, without moving the playhead while editing.
  useEffect(() => {
    if (!list || at >= 0 || !shown.length) return;
    const next = shown.find((f) => f.start >= curStart.current - 0.01) || shown[shown.length - 1];
    setCur(next.key);
  }, [list]);

  useEffect(() => {
    setState({ flashMarks: list ? { pid, list: shown, cur } : null });
  }, [list, cur]);
  useEffect(() => () => setState({ flashMarks: null }), []);

  const step = (d) => go(shown[at < 0 ? 0 : (at + d + shown.length) % shown.length]);
  const f = at >= 0 ? shown[at] : null;
  const skipped = (list || []).length - shown.length;

  if (!list) {
    return html`<div class="find-bar flash-bar" role="region" aria-label="閃幀檢查"><span class="flash-msg dim">檢查中…</span></div>`;
  }
  if (!shown.length) {
    return html`<div class="find-bar flash-bar is-done" role="region" aria-label="閃幀檢查">
      <${Icon} name="check" size=${15} />
      <span class="flash-msg">沒有閃幀了${skipped ? `（已略過 ${skipped} 處）` : ""}，可以輸出</span>
      <${Button} size="sm" kind="primary" icon="film" onClick=${() => { onClose(); openExportDialog("video"); }}>輸出影片<//>
      <${IconButton} icon="x" size=${14} title="關閉" onClick=${onClose} />
    </div>`;
  }
  return html`<div class="find-bar flash-bar" role="region" aria-label="閃幀檢查">
    <${Icon} name="alert" size=${15} />
    <span class="flash-count mono">${at >= 0 ? at + 1 : "–"} / ${shown.length}</span>
    <button type="button" class="flash-msg flash-link" title=${f ? `${flashTitle(f)}\n點一下再跳到這裡` : "點一下跳到第一處"}
      onClick=${() => go(f || shown[0])}>
      ${f ? html`<b class="mono">${flashTime(f.start)}</b> ${flashText(f)}` : "按 › 跳到第一處"}
    </button>
    <${IconButton} icon="chevron-left" size=${14} title="上一處" onClick=${() => step(-1)} />
    <${IconButton} icon="chevron-right" size=${14} title="下一處" onClick=${() => step(1)} />
    <${Button} size="sm" disabled=${!f} title="這裡是刻意的（例如跳幀效果），之後不再提醒" onClick=${() => f && skipFlash(f.key)}>略過<//>
    <${IconButton} icon="x" size=${14} title="關閉閃幀檢查" onClick=${onClose} />
  </div>`;
}

export function closeFlashReview() {
  if (getState().flashReview) setState({ flashReview: null });
}
