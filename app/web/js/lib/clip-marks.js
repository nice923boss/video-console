// Where the preview sound went over 0 dB while playing: the red dots on the timeline ruler (the whole mix) and
// a timeline row's red level bar (that row), both kept by audio-meter.js. A spot is marked when it goes over
// and unmarked once it plays again at normal speed with GAP seconds of clean sound on both sides, so a level
// that has been turned down stops showing as clipping.
export const GAP = 0.5; // seconds: an over this close to a marked one is the same spot
const STEP = 0.25; // seconds: a longer jump of the playhead between two meter frames is a seek, not playback

const ahead = (run, t) => !!run && t >= run.to && t - run.to <= STEP;

// One meter frame. `marks` are the marked times (sorted); `run` is the stretch {from, to} played through at
// normal speed since the last over, seek or pause, or null. `frame` is {t, end, playing, rate, over}: the
// playhead, the sequence length, the clock state, and whether the sound is over 0 dB now (null: no reading).
// Returns {marks, run}; `marks` is the array passed in when nothing changed.
export function stepMarks(marks, run, frame) {
  const { t, end, playing, rate, over } = frame;
  if (!playing || over === null) return { marks, run: null };
  const normal = rate === 1;
  if (over) {
    const near = marks.some((m) => Math.abs(m - t) < GAP);
    return { marks: near ? marks : [...marks, t].sort((a, b) => a - b), run: normal ? { from: t, to: t } : null };
  }
  if (!normal) return { marks, run: null };
  const next = ahead(run, t) ? { from: run.from, to: t } : { from: t, to: t };
  const kept = marks.filter((m) => !(next.from <= Math.max(0, m - GAP) && Math.min(end, m + GAP) <= next.to));
  return { marks: kept.length === marks.length ? marks : kept, run: next };
}
