// Visible-range rendering (PF-02): a long sequence only builds the clips near the screen. The window covers
// the part on screen plus one screen on each side and moves a whole screen at a time, so scrolling re-renders
// the timeline once per screen instead of once per frame.
import { useEffect, useState } from "../lib/h.js";
import { clock, setTime } from "../lib/clock.js";

// Null (draw everything) until the timeline knows its width.
export function useViewWindow(scrollRef, viewW, pps, anchorRef) {
  const [, setPage] = useState(0);
  useEffect(() => {
    const sc = scrollRef.current;
    if (!sc || !viewW) return undefined;
    const onScroll = () => setPage(Math.floor(sc.scrollLeft / viewW));
    sc.addEventListener("scroll", onScroll);
    return () => sc.removeEventListener("scroll", onScroll);
  }, [viewW]);
  const sc = scrollRef.current;
  if (!sc || !viewW) return null;
  // Right after a zoom the scroll position is only moved to its anchor once this render is on screen.
  const a = anchorRef.current;
  const left = a ? Math.max(0, a.time * pps - a.offset) : sc.scrollLeft;
  const page = Math.floor(left / viewW);
  return { from: ((page - 1) * viewW) / pps, to: ((page + 2) * viewW) / pps };
}

export const inView = (win, start, length) => !win || (start < win.to && start + Math.max(0, length) > win.from);

// A panel outside the timeline (the caption find bar) scrolls the lanes to time t, as a caption jump does: only when
// t is out of view. The timeline listens for it.
export const REVEAL_EVENT = "vc-tl-reveal";
export const revealTime = (t) => document.dispatchEvent(new CustomEvent(REVEAL_EVENT, { detail: t }));

// A panel outside the timeline (the flash frame bar) zooms the lanes in to at least pps px a second with time t
// mid-view, so a gap of a few frames shows.
export const ZOOM_EVENT = "vc-tl-zoom-to";
export const zoomToTime = (t, pps) => document.dispatchEvent(new CustomEvent(ZOOM_EVENT, { detail: { t, pps } }));

// Moves the playhead to t and scrolls the lanes to where it landed when that is out of view. For the keys and panel
// buttons that move the playhead while paused (↑ ↓, Home, End, the frame and second steps, 跳到開頭): the timeline
// follows the playhead by itself only while playing.
export function seekShown(t) {
  setTime(t);
  revealTime(clock.time);
}
