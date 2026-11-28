// The find and replace bar over the edit view (lib/keymap.js "edit.find" Ctrl+F and "edit.replace" Ctrl+H), for
// caption text as in a document: Enter and Shift+Enter go to the next and previous match, selecting its caption and
// moving the playhead to its start; 取代 replaces the current match and goes on to the next, 全部取代 replaces every
// one in a single undo step. Captions with a match are outlined on the timeline. The matching is lib/caption-find.js.
import { html, useLayoutEffect, useMemo, useRef, useState } from "../lib/h.js";
import { getState, setState } from "../lib/store.js";
import { clock, setTime } from "../lib/clock.js";
import { ops, undo, whenSaved } from "../lib/actions.js";
import { findMatches, indexOf, indexFrom, stepMatch, replaceAt, replaceAll } from "../lib/caption-find.js";
import { revealTime } from "./tl-view.js";
import { showRow } from "./tl-track-pick.js";
import { Button, IconButton, comboLabel } from "./ui.js";
import { toast } from "./toast.js";

const warn = (text) => toast(text, { level: "warn", id: "caption-find", duration: 2000 });
const capCss = (id) => `.tl-cap[data-sel="caption:${id}"]`;
const ALL_KEY = "mod+alt+enter";

// The keys typed in the boxes, never while an input method is composing.
const keyIn = (e) => (e.isComposing || e.keyCode === 229 ? "" : e.key);

// request: {replace, seed, n} from the edit view; each Ctrl+F or Ctrl+H sends a new n, which focuses the bar again.
export function CaptionFindBar({ project, request, onClose }) {
  const [query, setQuery] = useState(request.seed || "");
  const [repl, setRepl] = useState("");
  const [matchCase, setMatchCase] = useState(false);
  const [withReplace, setWithReplace] = useState(request.replace);
  const [cur, setCur] = useState(null); // {id, at}: the match last gone to
  const [busy, setBusy] = useState(false);
  const findRef = useRef(null);
  const replRef = useRef(null);

  // The box the last Ctrl+F or Ctrl+H goes to, and the text it holds once rendered: Ctrl+H with something to find
  // already goes to the replacement box.
  const focusTo = useRef(null);
  useLayoutEffect(() => {
    if (request.seed) setQuery(request.seed);
    if (request.replace) setWithReplace(true);
    const text = request.seed || query;
    focusTo.current = request.replace && text ? { ref: replRef } : { ref: findRef, value: text };
  }, [request.n]);
  // After every render, so the replacement box is focused once it shows and the find box once it holds the picked
  // text (selected, so typing replaces it); in the same task as the key, so letters typed right after Ctrl+F land in
  // the box instead of reaching the timeline keys.
  useLayoutEffect(() => {
    const to = focusTo.current;
    const el = to && to.ref.current;
    if (!el || (to.value !== undefined && el.value !== to.value)) return;
    focusTo.current = null;
    el.focus();
    el.select();
  });

  const matches = useMemo(() => findMatches(project, query, { matchCase }), [project, query, matchCase]);
  const i = indexOf(matches, cur);

  const go = (m) => {
    setCur({ id: m.id, at: m.at });
    setState({ editSel: { type: "caption", id: m.id }, audioSel: null, clipSel: null });
    setTime(m.start);
    revealTime(m.start);
    requestAnimationFrame(() => requestAnimationFrame(() => showRow(capCss(m.id))));
  };

  const step = (dir) => {
    const k = stepMatch(matches, cur, dir, clock.time);
    return k < 0 ? warn(query ? "沒有符合的字幕" : "請先輸入要搜尋的文字") : go(matches[k]);
  };

  // The first press with no match gone to yet only finds one, as in a document.
  const replaceOne = async () => {
    if (busy) return;
    if (i < 0) {
      step(1);
      return;
    }
    const m = matches[i];
    const cap = (project.captions || []).find((c) => c.id === m.id);
    setBusy(true);
    const res = await ops([{ op: "caption.update", id: m.id, patch: { text: replaceAt(cap.text || "", m, repl) } }],
      { label: "取代字幕文字" });
    if (res) await whenSaved(res);
    setBusy(false);
    if (!res) return;
    const left = findMatches(getState().project, query, { matchCase });
    const k = indexFrom(left, m.ord, m.at + repl.length);
    if (k < 0) {
      setCur(null);
      toast("已經沒有符合的字幕", { id: "caption-find", duration: 2000 });
    } else go(left[k]);
  };

  const replaceEvery = async () => {
    if (busy) return;
    const { ops: list, count } = replaceAll(project, query, repl, { matchCase });
    if (!count) {
      warn(query ? "沒有符合的字幕" : "請先輸入要搜尋的文字");
      return;
    }
    if (!list.length) {
      warn("取代後的文字跟原本一樣，沒有變更");
      return;
    }
    setBusy(true);
    const res = await ops(list, { label: "全部取代字幕文字" });
    setBusy(false);
    if (!res) return;
    setCur(null);
    toast(`已取代 ${count} 處，共 ${list.length} 則字幕`, { level: "success", action: { label: "復原", fn: undo } });
  };

  const close = () => onClose();
  const onFindKey = (e) => {
    const key = keyIn(e);
    if (key !== "Enter" && key !== "Escape") return;
    e.preventDefault();
    e.stopPropagation();
    if (key === "Escape") close();
    else step(e.shiftKey ? -1 : 1);
  };
  const onReplKey = (e) => {
    const key = keyIn(e);
    if (key !== "Enter" && key !== "Escape") return;
    e.preventDefault();
    e.stopPropagation();
    if (key === "Escape") close();
    else if ((e.ctrlKey || e.metaKey) && e.altKey) replaceEvery();
    else replaceOne();
  };

  const n = matches.length;
  const count = !query ? "" : !n ? "沒有結果" : i >= 0 ? `${i + 1} / ${n}` : `${n} 個結果`;
  const ids = useMemo(() => [...new Set(matches.map((m) => m.id))], [matches]);
  const css = [ids.length && `${ids.map(capCss).join(",")}{outline:2px solid var(--warn);outline-offset:-2px}`,
    i >= 0 && `${capCss(matches[i].id)}{background:var(--warn-soft)}`].filter(Boolean).join("\n");

  return html`<div class="find-bar" role="search" aria-label="搜尋與取代字幕">
    <style>${css}</style>
    <${IconButton} icon=${withReplace ? "chevron-down" : "chevron-right"} size=${14} class="find-toggle"
      title=${withReplace ? "隱藏取代" : `顯示取代（${comboLabel("mod+h")}）`} onClick=${() => setWithReplace(!withReplace)} />
    <div class="find-rows">
      <div class="find-row">
        <input ref=${findRef} class="input find-input" value=${query} placeholder="搜尋字幕" aria-label="搜尋字幕"
          onInput=${(e) => setQuery(e.currentTarget.value)} onKeyDown=${onFindKey} />
        <button type="button" class=${`icon-btn find-case${matchCase ? " active" : ""}`} aria-pressed=${matchCase}
          title="區分大小寫" onClick=${() => setMatchCase(!matchCase)}>Aa</button>
        <span class="find-count mono" aria-live="polite">${count}</span>
        <${IconButton} icon="chevron-up" size=${15} title="上一個（Shift+Enter）" disabled=${!n} onClick=${() => step(-1)} />
        <${IconButton} icon="chevron-down" size=${15} title="下一個（Enter）" disabled=${!n} onClick=${() => step(1)} />
        <${IconButton} icon="x" size=${15} title="關閉（Esc）" onClick=${close} />
      </div>
      ${withReplace && html`<div class="find-row">
        <input ref=${replRef} class="input find-input" value=${repl} placeholder="取代為" aria-label="取代為"
          onInput=${(e) => setRepl(e.currentTarget.value)} onKeyDown=${onReplKey} />
        <${Button} size="sm" disabled=${!n || busy} title="取代目前這個，再到下一個（Enter）" onClick=${replaceOne}>取代<//>
        <${Button} size="sm" disabled=${!n || busy} title=${`全部取代，一次復原（${comboLabel(ALL_KEY)}）`}
          onClick=${replaceEvery}>全部取代<//>
      </div>`}
    </div>
  </div>`;
}
