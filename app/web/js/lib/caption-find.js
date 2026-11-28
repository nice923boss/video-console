// Finding and replacing caption text, as in a document (components/caption-find-bar.js, Ctrl+F and Ctrl+H in the edit
// view). Every caption row is searched, title cards and switched-off captions too, in timeline order: by start time,
// then top row first. Pure, so tests run it in node.
import { rowOf } from "./caption-extend.js";

const EPS = 1e-6;
const num = (v) => Number(v || 0);

// The query as a global regular expression; the replacement goes through a function so "$1" stays literal.
function pattern(query, matchCase) {
  return new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), matchCase ? "gu" : "giu");
}

// The captions in timeline order.
export function captionOrder(project) {
  const row = rowOf(project);
  const rank = new Map([["main", 0], ...(project.captionTracks || []).map((t, i) => [t.id, i + 1])]);
  return [...(project.captions || [])].sort((a, b) => num(a.start) - num(b.start) || rank.get(row(a)) - rank.get(row(b)));
}

// Every occurrence: {id, ord, at, length, start, end}. ord is the caption's place in timeline order, at the offset
// in its text.
export function findMatches(project, query, { matchCase = false } = {}) {
  if (!query) return [];
  const re = pattern(query, matchCase);
  const out = [];
  captionOrder(project).forEach((cap, ord) => {
    for (const m of (cap.text || "").matchAll(re)) {
      out.push({ id: cap.id, ord, at: m.index, length: m[0].length, start: num(cap.start), end: num(cap.end) });
    }
  });
  return out;
}

// The index of the match {id, at} in matches, -1 when it is gone.
export const indexOf = (matches, cur) => (cur ? matches.findIndex((m) => m.id === cur.id && m.at === cur.at) : -1);

// The first match at or after the place (ord, at), wrapping to the first one; -1 when there are none.
export function indexFrom(matches, ord, at) {
  if (!matches.length) return -1;
  const i = matches.findIndex((m) => m.ord > ord || (m.ord === ord && m.at >= at));
  return i < 0 ? 0 : i;
}

// The match Enter (dir 1) or Shift+Enter (dir -1) goes to: the next or previous one from the current match, or with
// none current, the first in a caption still running at time t (the last before it, going back).
export function stepMatch(matches, cur, dir, t) {
  const n = matches.length;
  if (!n) return -1;
  const i = indexOf(matches, cur);
  if (i >= 0) return (i + dir + n) % n;
  const ahead = matches.findIndex((m) => m.end > t + EPS);
  const first = ahead < 0 ? n : ahead;
  return dir > 0 ? first % n : (first - 1 + n) % n;
}

// The caption text with match m replaced.
export const replaceAt = (text, m, repl) => text.slice(0, m.at) + repl + text.slice(m.at + m.length);

// Replace all: the caption.update ops (one per caption that changes), the occurrences replaced and the captions.
export function replaceAll(project, query, repl, { matchCase = false } = {}) {
  if (!query) return { ops: [], count: 0 };
  const re = pattern(query, matchCase);
  const list = [];
  let count = 0;
  for (const cap of captionOrder(project)) {
    const text = cap.text || "";
    const next = text.replace(re, () => {
      count += 1;
      return repl;
    });
    if (next !== text) list.push({ op: "caption.update", id: cap.id, patch: { text: next } });
  }
  return { ops: list, count };
}
