// The volume line on an audio block: volume against time over the waveform (silent at the bottom, 100% at mid
// height, 400% at the top), with a dot on each key. On a selected block, dragging the line up or down moves the
// two keys either side of the pointer by the same amount (before the first key or after the last: that key;
// no keys: the whole clip's volume), so the stretch between two keys can be lowered or pulled down to mute it.
// Dragging a dot moves that one key: sideways in time (it stays between its neighbours and inside the clip),
// up or down in volume; holding Shift keeps it to whichever of the two the pointer moved more.
import { html, useState, useRef } from "../lib/h.js";
import { ops, updateShot } from "../lib/actions.js";
import { round, clamp, fmtSeconds } from "../lib/format.js";
import { valueAt } from "../lib/keyframes.js";
import { dragPointer, Tip } from "./tl-tracks.js";

const up = (v) => Math.sqrt(clamp(v, 0, 4) / 4); // 0..1 up the block
const level = (f) => 4 * f * f;
const DRAG_SPAN = 100; // px of drag for the block's full height at least, so a short block still adjusts finely
const MIN_GAP = 0.01; // seconds a dragged key keeps from its neighbours, so the keys keep their order

// The keys a drag at t (seconds into the clip) moves.
function segment(keys, t) {
  if (!keys.length) return [];
  const i = keys.findIndex((k) => k.t > t);
  if (i === 0) return [0];
  if (i === -1) return [keys.length - 1];
  return [i - 1, i];
}

// The click that follows a drag must not reach the block (a 原聲 block would reselect its shot).
function swallowClick() {
  const stop = (c) => c.stopPropagation();
  window.addEventListener("click", stop, { capture: true, once: true });
  setTimeout(() => window.removeEventListener("click", stop, { capture: true }), 0);
}

// keys: [{t, volume}] seconds into the clip, in time order (they may lie past its ends); volume: the plain
// volume when there are none; max: the most a drag may reach; start: the clip's place on the timeline, for the
// drag tip. onCommit({keys, volume}, label) once, on release (one undo step); keys not moved keep their objects.
function VolumeLine({ keys, volume, length, pps, active, start = 0, max = 4, onCommit }) {
  const [live, setLive] = useState(null);
  const svg = useRef(null);
  const shown = live || { keys, volume };
  const w = Math.max(1, length * pps);
  const item = { keyframes: shown.keys };
  const at = (t) => (shown.keys.length ? Number(valueAt(item, "volume", t, 1)) : shown.volume);
  const times = [0, ...shown.keys.map((k) => k.t).filter((t) => t > 0 && t < length), length];
  const points = times.map((t) => `${(t * pps).toFixed(1)},${(100 * (1 - up(at(t)))).toFixed(2)}`).join(" ");
  const raise = (v, dy, span) => (dy ? round(level(clamp(up(v) + dy / Math.max(span, DRAG_SPAN), 0, up(max))), 2) : v);

  const drag = (e, label, step) => {
    const box = svg.current.getBoundingClientRect();
    const y0 = e.clientY;
    let next = null;
    dragPointer(e, {
      axis: "xy",
      threshold: 2,
      onMove: (dx, ev) => {
        const out = step(dx, y0 - ev.clientY, box, ev);
        next = out.next;
        setLive({ ...next, tip: out.tip });
      },
      onEnd: (moved, ev, cancelled) => {
        setLive(null);
        if (!moved) return;
        swallowClick();
        if (!cancelled && next) onCommit(next, label);
      },
    });
  };

  const beginLine = (e) => {
    const box = svg.current.getBoundingClientRect();
    const x = e.clientX - box.left;
    const moving = segment(keys, x / pps);
    drag(e, "拖曳音量線", (dx, dy, b) => {
      const next = keys.length
        ? { keys: keys.map((k, i) => (moving.includes(i) ? { ...k, volume: raise(k.volume, dy, b.height) } : k)), volume }
        : { keys, volume: raise(volume, dy, b.height) };
      const v = next.keys.length ? next.keys[moving[0]].volume : next.volume;
      return { next, tip: { t: x / pps, text: `${Math.round(v * 100)}%` } };
    });
  };

  const beginKey = (e, i) => {
    const k = keys[i];
    const lo = Math.max(0, i > 0 ? keys[i - 1].t + MIN_GAP : 0);
    const hi = Math.min(length, i + 1 < keys.length ? keys[i + 1].t - MIN_GAP : length);
    drag(e, "拖曳音量關鍵幀", (dx, dy, b, ev) => {
      const lock = ev.shiftKey ? (Math.abs(dx) >= Math.abs(dy) ? "time" : "volume") : null;
      const t = lock === "volume" || lo > hi ? k.t : round(clamp(k.t + dx / pps, lo, hi), 3);
      const v = lock === "time" ? k.volume : raise(k.volume, dy, b.height);
      const moved = { ...k, t, volume: v };
      return {
        next: { keys: keys.map((o, j) => (j === i ? moved : o)), volume },
        tip: { t, text: `${fmtSeconds(start + t, 2)}，${Math.round(v * 100)}%` },
      };
    });
  };

  return html`<svg ref=${svg} class=${`tl-vline${active ? " is-active" : ""}`} viewBox=${`0 0 ${w.toFixed(1)} 100`}
      preserveAspectRatio="none">
      <polyline class="tl-vline-path" points=${points} />
      ${active && html`<polyline class="tl-vline-hit" points=${points} onPointerDown=${beginLine}>
        <title>上下拖曳調整這兩個關鍵幀之間的音量，拉到最下面是靜音</title></polyline>`}
    </svg>
    ${shown.keys.map((k, i) => (k.t >= 0 && k.t <= length) && html`<i key=${i} class=${`tl-vdot${active ? " is-active" : ""}`}
      style=${`left:${k.t * pps}px;top:calc(13px + (100% - 15px) * ${(1 - up(k.volume)).toFixed(3)})`}
      title=${active ? "拖曳關鍵幀：左右改時間，上下改音量；按住 Shift 只改其中一項" : null}
      onPointerDown=${active ? (e) => beginKey(e, i) : null}></i>`)}
    <${Tip} tip=${live && live.tip} pps=${pps} />`;
}

// An audio clip's line: its volume keys, else its volume.
export function AudioVolumeLine({ item, length, pps, active, start }) {
  const keys = (item.keyframes || []).filter((k) => "volume" in k);
  if (!active && !keys.length) return null;
  const commit = (next, label) => {
    const moved = new Map(keys.map((k, i) => [k, next.keys[i]]));
    const patch = keys.length ? { keyframes: item.keyframes.map((k) => moved.get(k) || k).sort((a, b) => a.t - b.t) }
      : { volume: next.volume };
    ops([{ op: "audio.update", id: item.id, patch }], { label });
  };
  return html`<${VolumeLine} keys=${keys} volume=${Number(item.volume ?? 1)} length=${length} pps=${pps} active=${active}
    start=${start} onCommit=${commit} />`;
}

// A shot's own sound: its volume times the version's hand-set keys (gainKeys, file seconds), else its volume.
export function SourceVolumeLine({ clip, pps, active }) {
  const gain = clip.take.gainKeys || [];
  if (!active && !gain.length) return null;
  const sp = clip.speed || 1;
  const base = Number(clip.shot.volume ?? 1);
  const keys = gain.map((k) => ({ t: (k.t - clip.in) / sp, volume: base * k.volume }));
  const commit = (next, label) => {
    if (!keys.length) return updateShot(clip.shot.id, { volume: next.volume }, { label });
    const gainKeys = gain.map((k, i) => (next.keys[i] === keys[i] ? k
      : { ...k, t: round(clip.in + next.keys[i].t * sp, 3), volume: round(next.keys[i].volume / base, 4) }));
    return ops([{ op: "take.update", id: clip.take.id, patch: { gainKeys } }], { label });
  };
  // At 0% shot volume the keys cannot be raised; the 原聲音量 slider brings the whole shot back first.
  return html`<${VolumeLine} keys=${keys} volume=${base} length=${clip.length} pps=${pps} start=${clip.start}
    active=${active && (base > 0 || !keys.length)} max=${keys.length ? Math.min(4, base * 4) : 4} onCommit=${commit} />`;
}
