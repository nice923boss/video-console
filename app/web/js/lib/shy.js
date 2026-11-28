// Shy tracks on the edit timeline (as in After Effects): rows marked shy fold out of the track list while the switch
// is on. Only the timeline's rows: the preview and the export keep every track. Kept per viewer and per project in
// localStorage ("vc.timeline.shy" = {[projectId]: {keys, on}}, lib/prefs.js), so it never enters the undo history.
// Pure, so tests run it in node.

export const SHY_PREF = "vc.timeline.shy";
const NONE = { keys: [], on: false };

const isShy = (v) => !!v && Array.isArray(v.keys) && v.keys.every((k) => typeof k === "string");
export const validShyPrefs = (v) => !!v && typeof v === "object" && !Array.isArray(v) && Object.values(v).every(isShy);

// The rows that are not tracks of their own never fold.
const FIXED = new Set(["add-layer", "add-audio"]);

// The key a row is marked by: every 配音 row ("voice-0", "voice-1", …, repacked as voice-overs move) is one.
export const shyKey = (rowKey) => (FIXED.has(rowKey) ? null : /^voice-\d+$/.test(rowKey) ? "voice" : rowKey);

export const shyOf = (prefs, pid) => ({ ...NONE, ...((prefs || {})[pid] || {}) });

export const withShy = (prefs, pid, patch) => ({ ...(prefs || {}), [pid]: { ...shyOf(prefs, pid), ...patch } });

export const toggleKey = (keys, key) => (keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key]);

// True when the row is folded away now.
export const isFolded = (shy, rowKey) => {
  const k = shyKey(rowKey);
  return !!(shy.on && k && shy.keys.includes(k));
};

// lib/track-select.js rows without the folded ones, so 1 to 4 and Alt+↑/↓ never pick a clip that is out of sight.
export const unfoldedRows = (rows, shy) => rows.filter((r) => !isFolded(shy, r.key));
