// Pasting a caption (edit.paste), also one copied in another project. It lands on its own row while this project
// has that row, else on the main 字幕 row. When it would overlap a caption there, the user is asked whether to put
// it on a new row instead (`busy`). Its style is the one it had, else one here that looks the same, else the copied
// one is added, unless the project is at the style limit (the caption then takes the project default). Pure, so
// tests run it in node.
import { MAX_STYLES, sameLook, styleById, uniqueName } from "./caption-style.js";
import { newId } from "./format.js";

const EPS = 1e-3;
const MAIN = "字幕";

// base while no name in `names` is the same, else with a number behind it.
export function freeName(names, base, max = 40) {
  return names.includes(base) ? numbered(names, base, max) : base;
}

function numbered(names, base, max = 40) {
  const stem = base.replace(/ \d+$/, "").slice(0, max - 4);
  const taken = new Set(names);
  let n = 2;
  while (taken.has(`${stem} ${n}`)) n += 1;
  return `${stem} ${n}`;
}

// A row name not taken yet: "字幕 2", "字卡疊加 3".
const rowName = (tracks, base) => numbered([MAIN, ...tracks.map((t) => t.name || MAIN)], base);

// The row to offer when the paste overlaps: the copied row when this project lacks it (later pastes land on it
// too), else a new one named after the busy row, right below it.
export function newRow(tracks, row, track) {
  const index = row ? tracks.findIndex((t) => t.id === row) + 1 : 0;
  if (track && !tracks.some((t) => t.id === track.id)) {
    const name = track.name || MAIN;
    const taken = name === MAIN || tracks.some((t) => t.name === name);
    return { op: "captionTrack.add", track: { id: track.id, name: taken ? rowName(tracks, name) : name }, index };
  }
  const here = row ? tracks.find((t) => t.id === row).name || MAIN : MAIN;
  return { op: "captionTrack.add", track: { id: newId("ct"), name: rowName(tracks, here) }, index };
}

// The style a pasted caption takes: {list: the captionStyle.add to run first, style: its id, notes: for the user}.
export function captionLook(project, item, style) {
  const look = item.style || null;
  if (!look || styleById(project, look)) return { list: [], style: look, notes: [] };
  const styles = project.captionStyles || [];
  const same = style && styles.find((s) => sameLook(s, style));
  if (same) return { list: [], style: same.id, notes: [] };
  if (style && styles.length < MAX_STYLES) {
    const name = uniqueName(project, style.name);
    return { list: [{ op: "captionStyle.add", item: { ...style, name } }], style: look, notes: [`新增字幕樣式「${name}」`] };
  }
  return { list: [], style: null, notes: style ? [`字幕樣式已達 ${MAX_STYLES} 個上限，改用專案預設樣式`] : [] };
}

// track, style: the caption's row and style in the project it was copied from (null: the main row, the default);
// start, end: where it pastes. Returns {list, track, style, notes, busy}: ops to run before its caption.add, the row
// and style it takes, what was added or dropped (for the user), and when it overlaps a caption on that row,
// busy = {row: that row's name, add: the captionTrack.add of the row to offer instead}.
export function captionHome(project, item, track, style, start, end) {
  const tracks = project.captionTracks || [];
  const row = tracks.some((t) => t.id === item.track) ? item.track : null;
  const { list, style: look, notes } = captionLook(project, item, style);
  const ids = new Set(tracks.map((t) => t.id));
  const onRow = (c) => (ids.has(c.track) ? c.track : null) === row;
  const overlaps = (project.captions || []).some((c) => onRow(c)
    && Number(c.start) < end - EPS && start < Number(c.end) - EPS);
  const busy = overlaps
    ? { row: row ? tracks.find((t) => t.id === row).name || MAIN : MAIN, add: newRow(tracks, row, track) }
    : null;
  return { list, track: row, style: look, notes, busy };
}
