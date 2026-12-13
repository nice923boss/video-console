// Mirror of app/vc/multicam.py for the multicam panel (components/multicam-panel.js): which camera files recorded
// the moment at the playhead, which one the picture and the sound use there, and the switch points of a shot.
// The switching itself is done on the server (POST /edit mcPicture, mcAudio), so the two never disagree on the ops.
import { audioLength, audioMedia, clipIndexAt, clipSpeed, CAM_TRACK } from "./sequence.js";

const EPS = 1e-3;
const SYNC_TOLERANCE = 0.5; // seconds a camera clip may be off the shot under it and still count as the same moment
const CAM_NAME = /^(?:cam[_\s]?([a-z])|([a-z][a-z0-9_]{0,19})\s*機)$/i;

// The camera an upper track shows: as marked, else from its name ("B 機", "CAM B"); "" for other tracks.
export function layerCam(layer) {
  if (layer.cam) return layer.cam;
  const hit = CAM_NAME.exec(String(layer.name || "").trim());
  return hit ? (hit[1] || hit[2]).toUpperCase() : "";
}

export function camLayers(project) {
  const out = new Map();
  for (const layer of project.layers || []) {
    const cam = layerCam(layer);
    if (cam) out.set(layer.id, cam);
  }
  return out;
}

// {root, offset}: the library item whose clock a file uses and the second of it where the file starts.
export function rootOf(project, mediaId) {
  const media = project.media || {};
  let item = media[mediaId];
  let offset = 0;
  const seen = new Set();
  while (item && !seen.has(item.id)) {
    seen.add(item.id);
    const src = item.source || {};
    if (item.sync || src.tool !== "stabilize" || !(src.from in media)) return { root: item, offset };
    offset += Number(src.start || 0);
    item = media[src.from];
  }
  return null;
}

// rootOf for a shot's version: stabilized versions lead to their parent, a version to the item with its file.
export function takeRoot(project, take) {
  const takes = project.takes || {};
  let offset = 0;
  const seen = new Set();
  while (take && !seen.has(take.id)) {
    seen.add(take.id);
    const src = take.source || {};
    if (src.tool === "stabilize" && src.from in takes) {
      offset += Number(src.start || 0);
      take = takes[src.from];
      continue;
    }
    const media = Object.values(project.media || {}).find((m) => m.file === take.file);
    const hit = media ? rootOf(project, media.id) : null;
    return hit ? { root: hit.root, offset: hit.offset + offset } : null;
  }
  return null;
}

export const toClock = (root, s) => root.sync.t0 + root.sync.rate * s;
export const fromClock = (root, g) => (g - root.sync.t0) / root.sync.rate;

// {root, offset} of the camera a shot's footage came from when it is aligned; null for stills and slates.
export function mainClock(project, clip) {
  if (!clip || clip.source !== "video") return null;
  const hit = takeRoot(project, clip.take);
  return hit && hit.root.sync ? hit : null;
}

export const clockAt = (clip, main, t) => toClock(main.root, main.offset + clip.in + (t - clip.start) * clip.speed);

// The aligned files of other cameras that recorded the moment at timeline time t: {mediaId, cam, name, s, hasAudio}.
export function angles(project, clip, t) {
  const main = mainClock(project, clip);
  if (!main) return [];
  const g = clockAt(clip, main, t);
  const out = [];
  for (const media of Object.values(project.media || {})) {
    if (!media.sync || media.id === main.root.id || media.trashed) continue;
    if (media.kind !== "video" || media.sync.cam === main.root.sync.cam) continue;
    const s = fromClock(media, g);
    if (s >= -EPS && s <= Number(media.duration || 0) + EPS) {
      out.push({ mediaId: media.id, cam: media.sync.cam, name: media.name || "", s: Math.max(0, s), hasAudio: !!media.hasAudio });
    }
  }
  const cmp = (x, y) => (x < y ? -1 : x > y ? 1 : 0);
  return out.sort((a, b) => cmp(a.cam, b.cam) || cmp(a.name, b.name));
}

const ovEnd = (o) => Number(o.start) + Number(o.length);
const auEnd = (project, a) => Number(a.start) + audioLength(a, audioMedia(project, a));

// Camera clips on the camera tracks, topmost track first, and the other cameras' sound clips.
function camOverlays(project) {
  const cams = camLayers(project);
  const rank = new Map((project.layers || []).map((l, i) => [l.id, i]));
  return (project.overlays || []).filter((o) => cams.has(o.layer) && !o.disabled)
    .sort((a, b) => rank.get(b.layer) - rank.get(a.layer));
}
const camAudio = (project) => (project.audio || []).filter((a) => a.track === CAM_TRACK && !a.muted);

// What a clip shows or plays: {mediaId (the camera's library item), cam}.
function camOf(project, mediaId) {
  const hit = rootOf(project, mediaId);
  const root = hit && hit.root;
  return root ? { mediaId: root.id, cam: (root.sync && root.sync.cam) || "?" } : null;
}

// Whether a camera clip at t shows the same moment as the shot under it; one from another time is a cutaway (B-roll).
function inStep(project, clip, main, o, t) {
  const hit = rootOf(project, o.mediaId);
  if (!main || !hit || !hit.root.sync || hit.root.id === main.root.id) return false;
  const have = hit.offset + Number(o.in || 0) + (t - Number(o.start)) * clipSpeed(o, "video");
  return Math.abs(have - fromClock(hit.root, clockAt(clip, main, t))) <= SYNC_TOLERANCE;
}

// The camera the picture shows at t ("main": the shot's own) and the one the sound comes from. Given the shot under
// t, a camera clip from another moment is marked cutaway.
export function pictureAt(project, t, clip = null) {
  const o = camOverlays(project).find((x) => Number(x.start) <= t + EPS && t < ovEnd(x) - EPS);
  const cam = o && camOf(project, o.mediaId);
  if (!cam) return { mediaId: "main" };
  return clip && !inStep(project, clip, mainClock(project, clip), o, t) ? { ...cam, cutaway: true } : cam;
}

export function soundAt(project, t) {
  const a = camAudio(project).find((x) => Number(x.start) <= t + EPS && t < auEnd(project, x) - EPS);
  return (a && camOf(project, a.mediaId)) || { mediaId: "main" };
}

// The pieces of a shot by camera, as two rows: picture and sound. Each piece {a, b, mediaId, cam}; "main" pieces fill
// the gaps with the shot's own camera.
function rowOf(spans, lo, hi, mainCam) {
  const cut = spans.map((p) => ({ ...p, a: Math.max(lo, p.a), b: Math.min(hi, p.b) })).filter((p) => p.b - p.a > EPS)
    .sort((x, y) => x.a - y.a);
  const out = [];
  let at = lo;
  for (const p of cut) {
    if (p.a < at - EPS) continue; // a lower track's clip under one already taken
    if (p.a > at + EPS) out.push({ a: at, b: p.a, mediaId: "main", cam: mainCam });
    out.push(p);
    at = p.b;
  }
  if (hi > at + EPS) out.push({ a: at, b: hi, mediaId: "main", cam: mainCam });
  return out;
}

export function shotRows(project, clip) {
  const main = mainClock(project, clip);
  const mainCam = main ? main.root.sync.cam : "";
  const lo = clip.start;
  const hi = clip.start + clip.length;
  const pic = camOverlays(project).map((o) => ({ a: Number(o.start), b: ovEnd(o), ...camOf(project, o.mediaId),
    cutaway: !inStep(project, clip, main, o, Math.max(lo, Number(o.start))) }));
  const snd = camAudio(project).map((x) => ({ a: Number(x.start), b: auEnd(project, x), ...camOf(project, x.mediaId) }));
  return { picture: rowOf(pic.filter((p) => p.mediaId), lo, hi, mainCam), sound: rowOf(snd.filter((p) => p.mediaId), lo, hi, mainCam) };
}

// Video clips on upper tracks at t whose file has no place on the clock yet: one lined up by hand can align it
// (mcSyncFromOverlay).
export function unsyncedAt(project, t) {
  return (project.overlays || []).filter((o) => !o.disabled && Number(o.start) <= t + EPS && t < ovEnd(o) - EPS)
    .filter((o) => {
      const hit = rootOf(project, o.mediaId);
      return hit && hit.root.kind === "video" && !hit.root.sync;
    });
}

// Everything the panel shows at t, or null when there is no shot there.
export function multicamAt(project, clips, t) {
  const i = clipIndexAt(clips, t);
  const clip = i >= 0 ? clips[i] : null;
  if (!clip) return null;
  const main = mainClock(project, clip);
  return {
    index: i,
    clip,
    main,
    angles: main ? angles(project, clip, t) : [],
    picture: pictureAt(project, t, clip),
    sound: soundAt(project, t),
    unsynced: unsyncedAt(project, t),
  };
}

// File second of a camera's library item that is in step with the shot at t (a card's picture), or null.
export function angleTime(project, clip, main, mediaId, t) {
  if (!main) return null;
  if (mediaId === "main") return main.offset + clip.in + (t - clip.start) * clip.speed;
  const root = (project.media || {})[mediaId];
  return root && root.sync ? fromClock(root, clockAt(clip, main, t)) : null;
}

// Playback speed of a camera's file while it stays in step with the shot.
export const angleSpeed = (clip, main, root) => clipSpeed({ speed: clip.speed }, "video") * main.root.sync.rate / root.sync.rate;

// dB a camera's sound needs to play as loud as the shot's own (sync.loud, measured by the 對齊機位 job); 0 unmeasured.
export function levelGap(main, root) {
  const want = main && main.root.sync && main.root.sync.loud;
  const have = root && root.sync && root.sync.loud;
  return typeof want === "number" && typeof have === "number" ? want - have : 0;
}
