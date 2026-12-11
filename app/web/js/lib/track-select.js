// Selecting clips by track at the playhead: 1 to 4 pick the clip under the playhead on the caption rows, the upper
// tracks (adjustment layers and picture tracks), the picture row or the sound rows, again on the next row of the
// same kind when pressed again; Alt+↑ and Alt+↓ move the selection to the nearest row above or below with a clip
// under the playhead; ↑ and ↓ go to the edit points of the selected clip's row. The rows run top to bottom as the
// edit timeline draws them (components/timeline.js).
// Pure, so tests run it in node.
import { audioLength, audioMedia, audioTrack, musicTracks, VOICE_TRACK } from "./sequence.js";
import { rowOf } from "./caption-extend.js";

const EPS = 1e-6;
const num = (v) => Number(v || 0);

// The key-picked groups, in the order of their keys.
export const TRACK_GROUPS = ["caption", "upper", "video", "audio"];

// A video clip that plays its own sound has a clip on the 原聲 row.
export const playsOwnSound = (c) => c.source === "video" && c.take.hasAudio && !c.shot.audioDetached;

// Caption voice-overs share rows: each goes into the first row where it does not overlap.
export function packVoiceRows(project, items) {
  const rows = [];
  const ends = [];
  const sorted = [...items].sort((a, b) => num(a.start) - num(b.start));
  for (const item of sorted) {
    const start = num(item.start);
    const end = start + audioLength(item, audioMedia(project, item));
    const i = ends.findIndex((e) => e <= start + 1e-3);
    if (i < 0) {
      rows.push([item]);
      ends.push(end);
    } else {
      rows[i].push(item);
      ends[i] = end;
    }
  }
  return rows;
}

// Captions on one caption row that overlap in time go on separate lanes inside the row, so none hides another:
// each goes onto the first lane where it does not overlap. Returns { lane: {captionId: index}, count } (count >= 1).
export function packCaptionLanes(captions) {
  const ends = [];
  const lane = {};
  const sorted = [...captions].sort((a, b) => num(a.start) - num(b.start) || num(a.end) - num(b.end));
  for (const c of sorted) {
    let i = ends.findIndex((e) => e <= num(c.start) + 1e-3);
    if (i < 0) i = ends.push(0) - 1;
    ends[i] = num(c.end);
    lane[c.id] = i;
  }
  return { lane, count: Math.max(1, ends.length) };
}

// Captions on one lane that meet (the next starts where this one ends) are drawn as one bar, so the rounded corners
// do not leave a notch that reads as a gap: { next: ids meeting the next line, prev: ids meeting the line before }.
// at(c) gives the {start, end} a caption is drawn at (a dragged one where it is being dragged).
export function captionSeams(captions, { lane }, at = (c) => c) {
  const laneOf = (c) => lane[c.id] || 0;
  const sorted = [...captions].sort((a, b) => laneOf(a) - laneOf(b) || num(at(a).start) - num(at(b).start));
  const pairs = sorted.slice(1).map((c, i) => [sorted[i], c])
    .filter(([a, b]) => laneOf(a) === laneOf(b) && Math.abs(num(at(b).start) - num(at(a).end)) < 1e-3);
  return { next: new Set(pairs.map(([a]) => a.id)), prev: new Set(pairs.map(([, b]) => b.id)) };
}

// Every row that holds clips, top to bottom: {key, group, type, items: [{id, start, end}]}. type is the editSel
// type a click on the row's clips sets; the 原聲 row selects the shot, like the picture row.
export function trackRows(project, clips) {
  const span = (id, start, end) => ({ id, start, end });
  const sized = (x) => span(x.id, num(x.start), num(x.start) + num(x.length));
  const sound = (a) => span(a.id, num(a.start), num(a.start) + audioLength(a, audioMedia(project, a)));
  const capRow = rowOf(project);
  const caps = project.captions || [];
  const captionRow = (track, key) => ({ key, group: "caption", type: "caption",
    items: caps.filter((c) => capRow(c) === track).map((c) => span(c.id, num(c.start), num(c.end))) });
  const adjustments = project.adjustments || [];
  const overlays = project.overlays || [];
  const audio = project.audio || [];
  const shots = (list) => list.map((c) => span(c.shot.id, c.start, c.start + c.length));
  return [
    captionRow("main", "captions"),
    ...(project.captionTracks || []).map((t) => captionRow(t.id, `ct:${t.id}`)),
    ...(adjustments.length ? [{ key: "adjust", group: "upper", type: "adjust", items: adjustments.map(sized) }] : []),
    ...[...(project.layers || [])].reverse().map((layer) => ({ key: layer.id, group: "upper", type: "overlay",
      items: overlays.filter((o) => o.layer === layer.id).map(sized) })),
    { key: "video", group: "video", type: "shot", items: shots(clips) },
    ...(clips.some(playsOwnSound) ? [{ key: "source-audio", group: "audio", type: "shot", items: shots(clips.filter(playsOwnSound)) }] : []),
    ...packVoiceRows(project, audio.filter((a) => audioTrack(a) === VOICE_TRACK))
      .map((items, i) => ({ key: `voice-${i}`, group: "audio", type: "audio", items: items.map(sound) })),
    ...musicTracks(audio, (project.tracks || {}).musicOrder)
      .map(({ key, items }) => ({ key, group: "audio", type: "audio", items: items.map(sound) })),
  ];
}

// The row's clip under time t: one that runs on past t (the latest to start, when they overlap), else one that ends
// right at t, so a playhead left on a clip's end by Shift+↓ still finds it. null when there is none.
export function itemAt(row, t) {
  const hits = row.items.filter((x) => x.start <= t + EPS && t <= x.end + EPS);
  if (!hits.length) return null;
  const running = hits.filter((x) => t < x.end - EPS);
  return (running.length ? running : hits).reduce((a, b) => (b.start > a.start ? b : a));
}

// The index of the row the selection sits on: `last` ({key, type, id}, the row a key last picked) when it still holds
// the selection, else the first row with it, so a shot is on the picture row rather than 原聲. With nothing selected
// the commands act on the picture under the playhead, so that is the picture row. -1 when the selection is on no row.
export function selRow(rows, sel, last = null) {
  if (!sel) return rows.findIndex((r) => r.key === "video");
  const has = (r) => r.type === sel.type && r.items.some((x) => x.id === sel.id);
  if (last && last.type === sel.type && last.id === sel.id) {
    const i = rows.findIndex((r) => r.key === last.key && has(r));
    if (i >= 0) return i;
  }
  return rows.findIndex(has);
}

// The row Alt+↑ (dir -1) / Alt+↓ (dir 1) step from: the selection's. With nothing selected ↓ starts at the top row
// (-1) and ↑ above the picture row, whose shot the timeline still shows as selected.
export const stepFrom = (rows, sel, dir, last = null) => (sel || dir < 0 ? selRow(rows, sel, last) : -1);

// 1 to 4: the first row of `group` with a clip under t, starting after row `from` when that row is in the group
// (so pressing the key again goes on to the group's next row, round to the first). {row, item} or null.
export function pickGroup(rows, group, t, from) {
  const idx = rows.map((r, i) => (r.group === group ? i : -1)).filter((i) => i >= 0);
  const k = idx.indexOf(from);
  const order = k < 0 ? idx : [...idx.slice(k + 1), ...idx.slice(0, k + 1)];
  for (const i of order) {
    const item = itemAt(rows[i], t);
    if (item) return { row: rows[i], item };
  }
  return null;
}

// ↑ (dir -1) and ↓ (dir 1) with a clip selected: the row's previous or next edit point, a start or end of its clips.
// ↑ takes the last one more than `back` seconds before t, so pressed just past a point (while playing) it goes on to
// the one before, as on the picture row; ↓ the first one after t. null when there is none that way.
export function editPointFrom(row, t, dir, back = 0.25) {
  const points = row.items.flatMap((x) => [x.start, x.end]);
  const ahead = dir < 0 ? points.filter((p) => p < t - back) : points.filter((p) => p > t + EPS);
  if (!ahead.length) return null;
  return dir < 0 ? Math.max(...ahead) : Math.min(...ahead);
}

// Alt+↑ (dir -1) and Alt+↓ (dir 1): the nearest row past row `from` that way with a clip under t, skipping empty
// rows. From no row (-1) it starts at the top or the bottom. {row, item} or null.
export function stepRow(rows, from, dir, t) {
  const first = from < 0 ? (dir > 0 ? 0 : rows.length - 1) : from + dir;
  for (let i = first; i >= 0 && i < rows.length; i += dir) {
    const item = itemAt(rows[i], t);
    if (item) return { row: rows[i], item };
  }
  return null;
}
