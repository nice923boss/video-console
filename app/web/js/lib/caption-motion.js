// Caption motion in the preview (CP-21), as vc/captions.py burns it in: "fade" fades the caption in and out
// (ASS \fad), "rise" also moves it up half a font size into place while it fades in (\move), "type" fades each
// character in one after another (a \t per character) and fades the line out. Both sides are linear in time.
import { round } from "./format.js";

export const MOTIONS = ["none", "fade", "rise", "type"];
const TYPE_STEP = 0.3; // as TYPE_STEP in vc/captions.py

export function motionKind(s) {
  const kind = MOTIONS.includes(s.motion) ? s.motion : "none";
  return kind === "type" && s.highlight ? "fade" : kind; // per-character fades would fight the highlight
}

// Seconds the caption takes to come in and to go out, scaled down together to fit a short caption.
export function motionSpans(s, duration) {
  if (motionKind(s) === "none") return [0, 0];
  let a = Math.max(0, Number(s.motionIn) || 0);
  let b = Math.max(0, Number(s.motionOut) || 0);
  if (a + b > duration && duration > 0) {
    const k = duration / (a + b);
    a *= k;
    b *= k;
  }
  return [a, b];
}

const ramp = (x) => Math.min(1, Math.max(0, x));

// The caption's look u seconds after it starts: opacity of the whole caption, how far below its place it is
// (pixels on a 1080-high frame) and, for "type", each visible character's opacity (null otherwise).
export function motionAt(s, cap, u, chars = 0) {
  const kind = motionKind(s);
  const [come, go] = motionSpans(s, cap.end - cap.start);
  const left = cap.end - cap.start - u;
  const fadeOut = go > 0 ? ramp(left / go) : 1;
  if (kind === "none") return { opacity: 1, dy: 0, chars: null };
  const fadeIn = come > 0 ? ramp(u / come) : 1;
  if (kind === "type") {
    if (!(come > 0)) return { opacity: fadeOut, dy: 0, chars: null };
    const d = Math.min(TYPE_STEP, come);
    const each = Array.from({ length: chars }, (_, i) => {
      const t0 = chars > 1 ? ((come - d) * i) / (chars - 1) : 0;
      return d > 0 ? ramp((u - t0) / d) : u >= t0 ? 1 : 0;
    });
    return { opacity: fadeOut, dy: 0, chars: each };
  }
  const dy = kind === "rise" && come > 0 ? (1 - fadeIn) * Math.round(Number(s.size) * 0.5) : 0;
  return { opacity: fadeIn * fadeOut, dy, chars: null };
}

// Fills a caption's text span with one span per visible character, for "type"; returns those spans.
export function fillTyped(span, text) {
  const cells = [];
  span.replaceChildren(...[...text].map((ch) => {
    if (/\s/.test(ch)) return ch;
    const cell = document.createElement("span");
    cell.textContent = ch;
    cells.push(cell);
    return cell;
  }));
  return cells;
}

// Applies the look at time u to a drawn caption: its block node and, for "type", its character spans.
export function paintMotion(node, cells, s, cap, u) {
  const m = motionAt(s, cap, u, cells ? cells.length : 0);
  node.style.opacity = m.opacity < 1 ? String(round(m.opacity, 3)) : "";
  node.style.translate = m.dy ? `0 ${round(m.dy / 10.8, 3)}cqh` : "";
  if (cells) cells.forEach((c, i) => { c.style.opacity = m.chars ? String(round(m.chars[i], 3)) : ""; });
}
