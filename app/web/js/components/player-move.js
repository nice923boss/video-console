// Moving the selected transparent upper-track clip (a p5 title card) in the preview, without rendering it again.
// Only the card's visible pixels take the pointer: a press there drags it (overlay x/y), a press on its
// transparent rest falls through to the stage as before. While the card is hovered, dragged or armed (pressed
// once, so the host has focus) a box outlines its visible content; the arrow keys then nudge it 1 px, with Shift
// 10 px. The moved position shows as a draft until the saved project arrives (drafts in player-engine.js).
import { alphaBounds, hitsAlpha, movedTo, nudgedTo, nudgePixels, offsetText } from "../lib/alpha-move.js";
import { releaseFocus } from "../lib/keys.js";

const DRAG_START_PX = 3;
const MASK_W = 256; // alpha mask width the hit test and the outline are worked out on
const NUDGE_IDLE_MS = 250; // arrow presses close together are saved once
const HOLD_MS = 2000;

const near = (a, b) => Math.abs(Number(a) - Number(b)) < 1e-6;

// env: {host, pip, pips: Map id -> overlay element record, project(), time(), playing(), rerender(), hooks}
// hooks.onOverlayMove(item, {x, y}, local) saves the move and returns the ops promise; hooks.overlayMoveNote(item)
// says how keyframes take it; hooks.onOverlayMoveStart() pauses playback; hooks.dragDisabled() as for captions.
export function createMover(env) {
  const { host, pip, pips, hooks } = env;
  const box = document.createElement("div");
  box.className = "pl-move-box";
  const label = document.createElement("span");
  label.className = "pl-move-label mono";
  box.appendChild(label);
  host.appendChild(box);
  host.tabIndex = -1;

  let id = null; // the overlay id that may move
  let draft = null; // {id, x, y, sent: bool}
  let drag = null;
  let hover = false;
  let armed = false;
  let mask = null; // {key, data, w, h, bounds}
  let canvas = null;
  let hoverFrame = 0;
  let nudgeTimer = 0;

  const enabled = () => !!hooks.onOverlayMove && !(hooks.dragDisabled && hooks.dragDisabled());

  // The movable clip's element record while it shows in the frame, else null.
  function current() {
    if (!id || !enabled()) return null;
    const ov = pips.get(id);
    return ov && ov.node.style.display === "block" ? ov : null;
  }

  const localOf = (ov) => env.time() - Number(ov.item.start || 0);

  function rawItem() {
    const project = env.project();
    return ((project && project.overlays) || []).find((o) => o.id === id) || null;
  }

  // The picture's alpha, MASK_W wide, read from the element as it shows now (a video's current frame).
  function alphaMask(ov) {
    const node = ov.node;
    const nw = ov.video ? node.videoWidth : node.naturalWidth;
    const nh = ov.video ? node.videoHeight : node.naturalHeight;
    if (!nw || !nh || (ov.video && node.readyState < 2)) return null;
    const key = `${ov.src}|${ov.video ? node.currentTime.toFixed(3) : ""}`;
    if (mask && mask.key === key) return mask;
    const w = Math.min(MASK_W, nw);
    const h = Math.max(1, Math.round((w * nh) / nw));
    if (!canvas) canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.clearRect(0, 0, w, h);
    try {
      ctx.drawImage(node, 0, 0, w, h);
      const data = ctx.getImageData(0, 0, w, h).data;
      mask = { key, data, w, h, bounds: alphaBounds(data, w, h) };
    } catch (err) {
      console.warn("p5 字卡透明度讀取失敗", err);
      mask = null;
    }
    return mask;
  }

  function hits(ov, e) {
    const m = alphaMask(ov);
    if (!m || !m.bounds) return false;
    const r = ov.node.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    return hitsAlpha(m.data, m.w, m.h, (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
  }

  // The x/y the clip shows at now: the draft while there is one, else its (keyed) value at the playhead.
  function shownAt(ov) {
    if (draft && draft.id === id) return { x: draft.x, y: draft.y };
    const s = ov.node.style;
    return { x: parseFloat(s.left) / 100 || 0, y: parseFloat(s.top) / 100 || 0 };
  }

  function draw() {
    const ov = current();
    const show = ov && !env.playing() && (hover || armed || drag);
    const m = show ? alphaMask(ov) : null;
    if (!m || !m.bounds) {
      box.style.display = "";
      return;
    }
    const hr = host.getBoundingClientRect();
    const r = ov.node.getBoundingClientRect();
    const b = m.bounds;
    const left = r.left - hr.left + b.x0 * r.width;
    const top = r.top - hr.top + b.y0 * r.height;
    Object.assign(box.style, {
      display: "block",
      left: `${left.toFixed(1)}px`,
      top: `${top.toFixed(1)}px`,
      width: `${((b.x1 - b.x0) * r.width).toFixed(1)}px`,
      height: `${((b.y1 - b.y0) * r.height).toFixed(1)}px`,
    });
    box.classList.toggle("is-active", !!drag || armed);
    box.classList.toggle("label-below", top < 28);
    const project = env.project();
    const at = shownAt(ov);
    const off = offsetText(at.x, at.y, project.settings.width, project.settings.height);
    const note = hooks.overlayMoveNote ? hooks.overlayMoveNote(rawItem()) : "";
    label.textContent = `X ${off.x}  Y ${off.y} px${note ? `　${note}` : ""}`;
  }

  function setDraft(x, y) {
    draft = { id, x, y, sent: false };
    env.rerender();
  }

  // Saves the draft; it stays on screen until the project shows it (sync) or the save fails.
  function commit() {
    const ov = pips.get(id);
    const item = rawItem();
    if (!draft || !ov || !item) return;
    const sent = draft;
    sent.sent = true;
    const drop = () => {
      if (draft !== sent) return;
      draft = null;
      env.rerender();
    };
    Promise.resolve(hooks.onOverlayMove(item, { x: sent.x, y: sent.y }, localOf(ov))).then(
      (res) => (res && res.changed ? setTimeout(drop, HOLD_MS) : drop()),
      drop,
    );
  }

  function onPointerDown(e) {
    if (e.button !== 0 || drag) return;
    const ov = current();
    if (!ov || !hits(ov, e)) return;
    e.stopPropagation();
    e.preventDefault();
    releaseFocus();
    host.focus({ preventScroll: true });
    armed = true;
    if (hooks.onOverlayMoveStart) hooks.onOverlayMoveStart();
    const pr = pip.getBoundingClientRect();
    drag = { pid: e.pointerId, x0: e.clientX, y0: e.clientY, w: pr.width, h: pr.height, from: shownAt(ov), moved: false };
    window.addEventListener("pointermove", onDragMove);
    window.addEventListener("pointerup", onDragEnd);
    window.addEventListener("pointercancel", onDragEnd);
    draw();
  }

  function onDragMove(e) {
    const d = drag;
    if (!d || e.pointerId !== d.pid) return;
    const dx = e.clientX - d.x0;
    const dy = e.clientY - d.y0;
    if (!d.moved && Math.hypot(dx, dy) < DRAG_START_PX) return;
    d.moved = true;
    const to = movedTo(d.from.x, d.from.y, dx / d.w, dy / d.h);
    setDraft(to.x, to.y);
  }

  function onDragEnd(e) {
    const d = drag;
    if (!d || e.pointerId !== d.pid) return;
    drag = null;
    window.removeEventListener("pointermove", onDragMove);
    window.removeEventListener("pointerup", onDragEnd);
    window.removeEventListener("pointercancel", onDragEnd);
    swallowClick(); // a press on the card arms it; it never toggles playback
    if (!d.moved) {
      draw();
      return;
    }
    if (e.type === "pointerup") commit();
    else {
      draft = null;
      env.rerender();
    }
  }

  function onHover(e) {
    if (drag || e.buttons) return;
    const { clientX, clientY } = e;
    if (hoverFrame) return;
    hoverFrame = requestAnimationFrame(() => {
      hoverFrame = 0;
      const ov = current();
      const on = !!ov && !env.playing() && hits(ov, { clientX, clientY });
      if (on === hover) return;
      hover = on;
      host.style.cursor = on ? "move" : "";
      draw();
    });
  }

  function onLeave() {
    if (!hover) return;
    hover = false;
    host.style.cursor = "";
    draw();
  }

  function onKeyDown(e) {
    const ov = current();
    if (!ov || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape") {
      e.stopPropagation();
      host.blur();
      return;
    }
    const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!step) return;
    e.stopPropagation();
    e.preventDefault();
    const project = env.project();
    const px = nudgePixels(e.shiftKey);
    const from = shownAt(ov);
    const to = nudgedTo(from.x, from.y, step[0] * px, step[1] * px, Number(project.settings.width), Number(project.settings.height));
    setDraft(to.x, to.y);
    clearTimeout(nudgeTimer);
    nudgeTimer = setTimeout(commit, NUDGE_IDLE_MS);
  }

  const onFocus = () => {
    armed = !!current();
    draw();
  };
  const onBlur = () => {
    armed = false;
    if (nudgeTimer && draft && !draft.sent) {
      clearTimeout(nudgeTimer);
      commit();
    }
    draw();
  };

  host.addEventListener("pointerdown", onPointerDown);
  host.addEventListener("pointermove", onHover);
  host.addEventListener("pointerleave", onLeave);
  host.addEventListener("keydown", onKeyDown);
  host.addEventListener("focus", onFocus);
  host.addEventListener("blur", onBlur);

  return {
    // The x/y to draw overlay itemId at instead of its saved ones, or null.
    draftFor(itemId) {
      return draft && draft.id === itemId ? draft : null;
    },
    // A new project: a saved draft it already shows is done.
    sync() {
      if (!draft || !draft.sent) return;
      const item = rawItem();
      const ov = pips.get(draft.id);
      if (!item || !ov) {
        draft = null;
        return;
      }
      if (savedAt(item, ov)) draft = null;
    },
    // Overlay id that may be moved (the selected p5 card), or null.
    setMovable(next) {
      if (next === id) return;
      if (nudgeTimer && draft && !draft.sent) {
        clearTimeout(nudgeTimer);
        commit();
      }
      id = next || null;
      mask = null;
      if (!id && document.activeElement === host) host.blur();
      hover = false;
      host.style.cursor = "";
      draw();
    },
    draw,
    destroy() {
      cancelAnimationFrame(hoverFrame);
      clearTimeout(nudgeTimer);
      if (drag) onDragEnd({ pointerId: drag.pid, type: "pointercancel" });
      host.removeEventListener("pointerdown", onPointerDown);
      host.removeEventListener("pointermove", onHover);
      host.removeEventListener("pointerleave", onLeave);
      host.removeEventListener("keydown", onKeyDown);
      host.removeEventListener("focus", onFocus);
      host.removeEventListener("blur", onBlur);
    },
  };

  // True when the saved item puts the clip where the draft does at the playhead.
  function savedAt(item, ov) {
    const at = env.valueAt(item, localOf(ov));
    return near(at.x, draft.x) && near(at.y, draft.y);
  }
}

// The click that follows a press on the card must not reach the stage, which would toggle playback.
function swallowClick() {
  const stop = (ev) => ev.stopPropagation();
  window.addEventListener("click", stop, { capture: true, once: true });
  setTimeout(() => window.removeEventListener("click", stop, { capture: true }), 0);
}
