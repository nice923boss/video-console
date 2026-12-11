// A copy of an upper-track clip whose picture is made from words that can be edited (a p5 card, an animated name
// card) gets a library item of its own. Editing and re-rendering a card relinks only its own item
// (app/vc/p5render.py, namecard_job.py), so with an item each the copy can change without touching the original.
// Both items show the same file until one of them is rendered again.
import { newId } from "./format.js";

const EDITABLE = ["p5", "namecard"];

// { mediaId, ops }: the id the copy should show, and the media.add that creates it (none for plain media).
export function ownMedia(project, mediaId) {
  const media = (project.media || {})[mediaId];
  if (!media || !EDITABLE.some((k) => media[k])) return { mediaId, ops: [] };
  const copy = {
    ...JSON.parse(JSON.stringify(media)),
    id: newId("m"), name: `${media.name || "字卡"} 副本`, created: Math.round(Date.now()) / 1000, favorite: false,
  };
  return { mediaId: copy.id, ops: [{ op: "media.add", media: copy }] };
}
