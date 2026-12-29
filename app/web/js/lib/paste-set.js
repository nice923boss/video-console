// Copying and pasting several timeline clips at once (components/tl-clipboard.js): shots with the captions, sound,
// upper-track clips and adjustment layers over them, into the same project or another one. Everything keeps its place
// against the others and its row. Pure, so tests run it in node.
//
// Where it lands: the shots go in after the shot under the playhead, and each other clip keeps its distance to the
// copied shot it started on (or the last one before it; the first one for what starts earlier). Without shots the
// earliest clip starts at the playhead. A row is reused while this project has it (same id, else same name) and it is
// free there, is added again when this project lacks it, and gets a new row beside it when it is taken.
import { newId, round } from "./format.js";
import { buildSequence, clipIndexAt, audioLength, audioMedia, audioTrack, VOICE_TRACK } from "./sequence.js";
import { clipRefs, borrowOps, NOTHING } from "./paste-borrow.js";
import { captionLook, freeName, newRow } from "./caption-paste.js";
import { styleById } from "./caption-style.js";
import { rowRole, speechRows, bgmRows } from "./duck.js";
import { MAX_ROW_NAME } from "./audio-names.js";
import { ownMedia } from "./own-media.js";

const EPS = 1e-3;
const clone = (x) => JSON.parse(JSON.stringify(x));
const num = (v) => Number(v || 0);
const add = (map, key, value) => map.set(key, [...(map.get(key) || []), value]);

// Snapshot of `items` ([{type, id}]) of the project: a caption brings its voice-overs, as copying it alone does.
export function copySet(project, clips, items) {
  const keys = new Set(items.map((x) => `${x.type}:${x.id}`));
  const pick = (type, list) => (list || []).filter((x) => keys.has(`${type}:${x.id}`));
  const starts = new Map(clips.map((c) => [c.shot.id, c.start]));
  const shots = pick("shot", project.shots);
  const captions = pick("caption", project.captions);
  const spoken = new Set(captions.map((c) => c.id));
  const audio = (project.audio || []).filter((a) => keys.has(`audio:${a.id}`) || (a.captionId && spoken.has(a.captionId)));
  const overlays = pick("overlay", project.overlays);
  const refs = [...shots.map((x) => clipRefs(project, "shot", x)), ...audio.map((x) => clipRefs(project, "audio", x)),
    ...overlays.map((x) => clipRefs(project, "overlay", x))];
  const styles = [...new Set(captions.map((c) => c.style).filter(Boolean))].map((id) => styleById(project, id)).filter(Boolean);
  return clone({
    items: items.map(({ type, id }) => ({ type, id })),
    shots: shots.map(({ parked, ...item }) => ({ item, start: starts.has(item.id) ? starts.get(item.id) : null })),
    captions, audio, overlays, adjustments: pick("adjust", project.adjustments), styles,
    layers: project.layers || [], captionTracks: project.captionTracks || [],
    tracks: { audioNames: {}, ...(project.tracks || {}) },
    refs: { media: [...new Set(refs.flatMap((r) => r.media))], takes: [...new Set(refs.flatMap((r) => r.takes))] },
  });
}

// Where the copied clips' times land, and where this project's own clips are once the shots are in (they follow their
// shots while linking is on, app/vc/linked.py follow_ops).
function timing(project, set, made, index, t, link) {
  const oldClips = buildSequence(project);
  const shots = [...project.shots.slice(0, index), ...made, ...project.shots.slice(index)];
  const starts = new Map((made.length ? buildSequence({ ...project, shots }) : oldClips).map((c) => [c.shot.id, c.start]));
  const anchors = set.shots.map((x, i) => ({ from: x.start, to: starts.get(made[i].id) }))
    .filter((a) => a.from != null && a.to != null).sort((a, b) => a.from - b.from);
  const first = Math.min(...[...set.captions, ...set.audio, ...set.overlays, ...set.adjustments].map((x) => num(x.start)));
  return {
    place(start) {
      const a = anchors.filter((x) => x.from <= num(start) + EPS).pop() || anchors[0] || { from: first, to: t };
      return Math.max(0, round(num(start) - a.from + a.to, 3));
    },
    now(item) {
      const start = num(item.start);
      const k = link && made.length && !item.fixed ? clipIndexAt(oldClips, start) : -1;
      return k < 0 ? start : Math.max(0, start + starts.get(oldClips[k].shot.id) - oldClips[k].start);
    },
  };
}

// Spans [from, to] pasted so far on each row, so two copied rows meeting on one row here do not cover each other.
function placedRows() {
  const rows = new Map();
  return {
    of: (row) => rows.get(row) || [],
    put: (row, spans) => rows.set(row, [...(rows.get(row) || []), ...spans]),
  };
}

const meets = (spans, others) => spans.some(([a, b]) => others.some(([c, d]) => a < d - EPS && c < b - EPS));

// Ops pasting `set` at time t, for one undo step: {list, items: what to select afterwards, notes: what the user should
// know, after: the shot the pasted ones follow (null: none)}. same: the project it was copied in; got: records copied
// in from the other project (already in `project`, withBorrowed); link: linking is on.
export function pasteSet(project, set, t, { same = false, got = NOTHING, link = true } = {}) {
  const notes = [];
  const clips = buildSequence(project);
  const k = clipIndexAt(clips, t);
  const index = k >= 0 ? clips[k].index + 1 : project.shots.length;
  const shotIds = new Map(set.shots.map((x) => [x.item.id, newId("s")]));
  const made = set.shots.map(({ item }) => ({
    ...clone(item), id: shotIds.get(item.id), name: same && item.name ? `${item.name} 副本` : item.name || "",
  }));
  const time = timing(project, set, made, index, t, link);
  const ids = new Map([...shotIds].map(([a, b]) => [`shot:${a}`, b]));
  // A reference to another copied item follows it to its copy; one to something left behind is dropped.
  const relink = (item, field, map) => (item[field] ? { [field]: map.get(item[field]) || null } : {});

  const captions = pasteCaptions(project, set, time, ids, relink, shotIds, notes);
  const audio = pasteSounds(project, set, time, ids, relink, shotIds, captions.ids, notes);
  const overlays = pasteOverlays(project, set, time, ids, got, notes);
  const adjusts = set.adjustments.map((item) => {
    const id = newId("adj");
    ids.set(`adjust:${item.id}`, id);
    return { op: "adjust.add", item: { ...clone(item), id, start: time.place(item.start) } };
  });
  const busyAdjusts = adjusts.filter(({ item }) => meets([[item.start, item.start + num(item.length)]],
    (project.adjustments || []).map((x) => [time.now(x), time.now(x) + num(x.length)])));
  if (busyAdjusts.length) notes.push(`${busyAdjusts.length} 個調整圖層和原有的重疊`);

  return {
    list: [...borrowOps(got, shotIds), ...overlays.before, ...captions.before,
      ...made.map((shot, i) => ({ op: "shot.add", shot, index: index + i })),
      ...captions.list, ...audio.list, ...overlays.list, ...adjusts],
    items: set.items.map(({ type, id }) => ({ type, id: ids.get(`${type}:${id}`) })).filter((x) => x.id),
    notes,
    after: made.length && k >= 0 ? clips[k] : null,
  };
}

function pasteCaptions(project, set, time, ids, relink, shotIds, notes) {
  let work = { ...project, captionTracks: project.captionTracks || [] };
  const own = new Map(set.captions.map((c) => [c.id, newId("c")]));
  const rowOf = (tracks, c) => (tracks.some((x) => x.id === c.track) ? c.track : null);
  const groups = new Map();
  for (const c of set.captions) {
    const start = time.place(c.start);
    add(groups, rowOf(set.captionTracks, c), { item: c, start, end: round(start + num(c.end) - num(c.start), 3) });
  }
  const before = [];
  const list = [];
  const placed = placedRows();
  let last = null; // the row the previous group landed on: one this project lacks goes below it
  for (const key of [null, ...set.captionTracks.map((x) => x.id)].filter((x) => groups.has(x))) {
    const group = groups.get(key);
    const from = set.captionTracks.find((x) => x.id === key);
    const home = from && (project.captionTracks || []).find((x) => x.id === key || (from.name && x.name === from.name));
    let row = home ? home.id : null;
    let op = null;
    const spans = group.map((x) => [x.start, x.end]);
    if (from && !home) {
      op = newRow(work.captionTracks, last, from);
      if (from.hidden) op.track.hidden = true;
    } else if (meets(spans, [...placed.of(row), ...(project.captions || [])
      .filter((c) => rowOf(project.captionTracks || [], c) === row)
      .map((c) => [time.now(c), time.now(c) + num(c.end) - num(c.start)])])) {
      op = newRow(work.captionTracks, row, null);
    }
    if (op) {
      before.push(op);
      row = op.track.id;
      const rows = [...work.captionTracks];
      rows.splice(op.index, 0, op.track);
      work = { ...work, captionTracks: rows };
      notes.push(`新增字幕軌道「${op.track.name}」`);
    }
    last = row;
    placed.put(row, spans);
    for (const { item, start, end } of group) {
      const look = captionLook(work, item, set.styles.find((s) => s.id === item.style) || null);
      before.push(...look.list);
      work = { ...work, captionStyles: [...(work.captionStyles || []), ...look.list.map((o) => o.item)] };
      for (const n of look.notes) if (!notes.includes(n)) notes.push(n);
      ids.set(`caption:${item.id}`, own.get(item.id));
      list.push({ op: "caption.add", item: { ...clone(item), id: own.get(item.id), start, end, track: row, style: look.style,
        ...relink(item, "shot", shotIds), ...relink(item, "sttShot", shotIds), ...relink(item, "pair", own) } });
    }
  }
  return { before, list, ids: own };
}

function pasteSounds(project, set, time, ids, relink, shotIds, captionIds, notes) {
  const groups = new Map();
  let lost = 0;
  for (const item of set.audio) {
    const media = audioMedia(project, item);
    if (!media) lost += 1;
    else {
      const start = time.place(item.start);
      add(groups, audioTrack(item), { item, start, end: start + audioLength(item, media) });
    }
  }
  if (lost) notes.push(`${lost} 段音訊的素材已不在，沒有貼上`);
  const tracks = project.tracks || {};
  const names = { ...(tracks.audioNames || {}) };
  const roles = { speechRows: [...speechRows(tracks)], bgmRows: [...bgmRows(tracks)] };
  let tuned = false;
  let added = 0;
  const placed = placedRows();
  const list = [];
  for (const [key, group] of groups) {
    const typed = (set.tracks.audioNames || {})[key] || "";
    let row = key;
    if (key !== VOICE_TRACK) {
      const inRow = (id) => (project.audio || []).filter((a) => audioTrack(a) === id);
      const twin = typed && Object.keys(names).find((id) => names[id] === typed && inRow(id).length);
      const home = inRow(key).length ? key : twin || null;
      const spans = group.map((x) => [x.start, x.end]);
      const busy = meets(spans, [...placed.of(home || key), ...inRow(home || key)
        .map((a) => [time.now(a), time.now(a) + audioLength(a, audioMedia(project, a))])]);
      row = busy ? newId("t") : home || key;
      placed.put(row, spans);
      if (busy || !home) {
        added += 1;
        const role = rowRole(set.tracks, key);
        if (role === "speech" && !roles.speechRows.includes(row)) roles.speechRows.push(row);
        if (role === "bgm" && !roles.bgmRows.includes(row)) roles.bgmRows.push(row);
        if (typed && !names[row]) names[row] = freeName(Object.values(names), typed, MAX_ROW_NAME);
        tuned = tuned || !!role || !!typed;
      }
    }
    for (const { item, start } of group) {
      const id = newId("a");
      ids.set(`audio:${item.id}`, id);
      const said = item.captionId && captionIds.get(item.captionId);
      const { captionId, track, ...rest } = clone(item);
      list.push({ op: "audio.add", item: { ...rest, id, start, ...(said ? { captionId: said } : { track: row }),
        ...relink(item, "shotId", shotIds) } });
    }
  }
  if (added) notes.push(`新增 ${added} 條音軌`);
  if (tuned) list.push({ op: "project.update", patch: { tracks: { audioNames: names, ...roles } } });
  return { list };
}

function pasteOverlays(project, set, time, ids, got, notes) {
  const layers = [...(project.layers || [])];
  const groups = new Map();
  let lost = 0;
  for (const item of set.overlays) {
    if (!(project.media || {})[item.mediaId]) lost += 1;
    else add(groups, item.layer, { item, start: time.place(item.start) });
  }
  if (lost) notes.push(`${lost} 個上方畫面的素材已不在，沒有貼上`);
  const order = set.layers.map((x) => x.id);
  const homes = new Map(); // copied track id -> the track here
  for (const x of set.layers) {
    const home = (project.layers || []).find((l) => l.id === x.id)
      || (x.name && (project.layers || []).find((l) => l.name === x.name));
    if (home) homes.set(x.id, home.id);
  }
  const before = [];
  const list = [];
  const placed = placedRows();
  for (const key of [...groups.keys()].sort((a, b) => order.indexOf(a) - order.indexOf(b))) {
    const group = groups.get(key);
    const from = set.layers.find((x) => x.id === key) || { id: key };
    let row = homes.get(key) || null;
    const spans = group.map((x) => [x.start, x.start + num(x.item.length)]);
    const busy = row && meets(spans, [...placed.of(row), ...(project.overlays || [])
      .filter((o) => o.layer === row).map((o) => [time.now(o), time.now(o) + num(o.length)])]);
    if (!row || busy) {
      const at = (id) => layers.findIndex((l) => l.id === id);
      const i = order.indexOf(key);
      const below = busy ? row : order.slice(0, Math.max(0, i)).reverse().map((x) => homes.get(x)).find(Boolean);
      const above = order.slice(i + 1).map((x) => homes.get(x)).find(Boolean);
      const index = below ? at(below) + 1 : above ? at(above) : layers.length;
      const layer = { id: busy ? newId("l") : key, ...(from.name && !busy ? { name: from.name } : {}),
        hidden: !!from.hidden, muted: !!from.muted };
      before.push({ op: "layer.add", layer, index });
      layers.splice(index, 0, layer);
      row = layer.id;
      homes.set(key, row);
    }
    placed.put(row, spans);
    for (const { item, start } of group) {
      const own = got.media.some((m) => m.id === item.mediaId) ? { mediaId: item.mediaId, ops: [] } : ownMedia(project, item.mediaId);
      const id = newId("o");
      ids.set(`overlay:${item.id}`, id);
      list.push(...own.ops, { op: "overlay.add", item: { ...clone(item), id, layer: row, mediaId: own.mediaId, start } });
    }
  }
  if (before.length) notes.push(`新增 ${before.length} 條上方畫面軌`);
  return { before, list };
}
