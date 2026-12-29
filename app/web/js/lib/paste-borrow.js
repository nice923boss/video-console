// A clip copied in another project and pasted here (components/tl-clipboard.js) can show library items and takes
// this project lacks. The paste copies them in first (POST /borrow, app/vc/borrow.py) and adds them in the same
// undo step as the clip.

// No records: a paste within the project.
export const NOTHING = { media: [], takes: [] };

// The library items and takes the clip shows, as the project it is copied in holds them: {media, takes} (ids).
// An upper-track clip shows a library item; a sound a library item or the take a shot's sound was detached from
// (a caption's voices too); a shot its versions and references (takes or library items), its backdrop and the
// pictures of its picture masks (library items).
export function clipRefs(project, type, item, voices = []) {
  const ids = [];
  if (type === "overlay") ids.push(item.mediaId);
  else if (type === "audio") ids.push(item.mediaId, item.takeId);
  else if (type === "caption") for (const v of voices) ids.push(v.mediaId, v.takeId);
  else if (type === "shot") {
    ids.push(item.activeImage, item.activeVideo, item.ref, ...(item.extraRefs || []), item.backdrop,
      ...(item.masks || []).map((m) => m && m.media));
  }
  const media = project.media || {};
  const takes = project.takes || {};
  const uniq = [...new Set(ids.filter((id) => typeof id === "string" && id))];
  return { media: uniq.filter((id) => media[id]), takes: uniq.filter((id) => takes[id]) };
}

// What of refs this project lacks, or null when it has them all.
export function missingRefs(project, refs) {
  const { media, takes } = refs || NOTHING;
  const lack = { media: media.filter((id) => !(project.media || {})[id]), takes: takes.filter((id) => !(project.takes || {})[id]) };
  return lack.media.length || lack.takes.length ? lack : null;
}

// lack in parts the server takes at a time (MAX_ITEMS in app/vc/borrow.py): a set of many clips can need more.
export function borrowParts(lack, size = 200) {
  const count = Math.ceil(Math.max(lack.media.length, lack.takes.length) / size);
  return Array.from({ length: count }, (_, i) => ({
    media: lack.media.slice(i * size, (i + 1) * size), takes: lack.takes.slice(i * size, (i + 1) * size),
  }));
}

// project with the copied records in, so what the paste checks and lays out finds them.
export const withBorrowed = (project, got) => ({
  ...project,
  media: { ...(project.media || {}), ...Object.fromEntries(got.media.map((m) => [m.id, m])) },
  takes: { ...(project.takes || {}), ...Object.fromEntries(got.takes.map((t) => [t.id, t])) },
});

// media.add / take.add ahead of the paste. shots: Map of copied shot id -> pasted shot id; a take of a copied shot
// becomes one of its copy, so the copy's 版本 tab lists it; any other take is a loose take here (shot null, as
// app/vc/takes.py keeps one whose shot is gone), since its shot is in the other project.
export function borrowOps(got, shots = new Map()) {
  return [
    ...got.media.map((media) => ({ op: "media.add", media })),
    ...got.takes.map((take) => ({ op: "take.add", take: { ...take, shot: shots.get(take.shot) || null } })),
  ];
}
