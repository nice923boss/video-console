// Names typed for audio rows (project.tracks.audioNames, by row key: a music track's key, "voice" for the 配音 rows,
// "source" for 原聲). A row without one keeps its default: 機位聲音, 音訊 n (music tracks numbered top to bottom),
// 配音, 原聲. Pure, so tests run it in node.
import { VOICE_TRACK, SOURCE_TRACK, CAM_TRACK, musicTracks } from "./sequence.js";

export const MAX_ROW_NAME = 40;

// The music tracks' keys top to bottom, without 機位聲音 (it keeps a name of its own and no number).
const numbered = (project) => musicTracks(project.audio || [], (project.tracks || {}).musicOrder)
  .map((m) => m.key).filter((k) => k !== CAM_TRACK);

export function defaultRowName(project, key) {
  if (key === VOICE_TRACK) return "配音";
  if (key === SOURCE_TRACK) return "原聲";
  if (key === CAM_TRACK) return "機位聲音";
  const i = numbered(project).indexOf(key);
  return i < 0 ? "音訊" : `音訊 ${i + 1}`;
}

export const typedRowName = (project, key) => ((project.tracks || {}).audioNames || {})[key] || "";

export const rowName = (project, key) => typedRowName(project, key) || defaultRowName(project, key);

// The project.update op that names the row; null when nothing changes. An empty name, or the default one, brings the
// default back.
export function renameRowOp(project, key, name) {
  const names = (project.tracks || {}).audioNames || {};
  const text = String(name || "").split(/\s+/).filter(Boolean).join(" ").slice(0, MAX_ROW_NAME);
  const typed = text && text !== defaultRowName(project, key) ? text : "";
  if (typed === (names[key] || "")) return null;
  const { [key]: _old, ...rest } = names;
  return { op: "project.update", patch: { tracks: { audioNames: typed ? { ...rest, [key]: typed } : rest } } };
}
