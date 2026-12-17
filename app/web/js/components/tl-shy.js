// Shy tracks on the edit timeline (lib/shy.js, as in After Effects): the toolbar switch with its picker, the
// right-click on a row's name and Shift+H. Only the timeline's rows fold; the preview and the export keep them all.
import { html } from "../lib/h.js";
import { usePref, readPref } from "../lib/prefs.js";
import { SHY_PREF, validShyPrefs, shyOf, withShy, toggleKey } from "../lib/shy.js";
import { keyHint, keyLabel } from "../lib/keymap.js";
import { openMenu } from "./overlay.js";
import { IconButton } from "./ui.js";
import { toast } from "./toast.js";

// rows: every row that can fold, top to bottom as drawn ({ key, name }); more(key), when given, returns extra menu
// items for that row's right-click (null for none). Returns the project's shy state, the Shift+H toggle, the
// row-name right-click (true when it handled the click) and the toolbar buttons.
export function useShy(project, rows, more = null) {
  const [prefs, setPrefs] = usePref(SHY_PREF, {}, validShyPrefs);
  const shy = shyOf(prefs, project.id);
  // Reads go to the saved pref so a menu reopened after a click (before the timeline renders again) builds on it.
  const now = () => shyOf(readPref(SHY_PREF, {}, validShyPrefs), project.id);
  const set = (patch) => setPrefs(withShy(readPref(SHY_PREF, {}, validShyPrefs), project.id, patch));
  const count = (s) => rows.filter((r) => s.keys.includes(r.key)).length;

  const toggle = (anchor = null) => {
    const s = now();
    if (!count(s)) {
      if (anchor) return menu(anchor);
      return toast("還沒有標記要收起的軌道：在軌道名稱上按右鍵，或按工具列收起按鈕旁的箭頭勾選", { id: "tl-shy" });
    }
    set({ on: !s.on });
    toast(s.on ? "已展開全部軌道" : `已收起 ${count(s)} 條軌道（預覽與輸出不受影響）`, { id: "tl-shy", duration: 1500 });
  };
  // Each tick reopens the menu at the same button, so several rows can be marked in a row.
  const menu = (anchor) => {
    const s = now();
    const n = count(s);
    const mark = (key) => {
      set({ keys: toggleKey(now().keys, key) });
      if (document.contains(anchor)) menu(anchor);
    };
    openMenu(anchor, [
      { header: "收起時從時間軸隱藏（預覽與輸出不受影響）" },
      ...rows.map((r) => ({ label: r.name, checked: s.keys.includes(r.key), onClick: () => mark(r.key) })),
      { divider: true },
      { label: s.on && n ? "展開全部軌道" : "收起勾選的軌道", icon: "fold", hint: keyLabel("edit.shyToggle"),
        disabled: !n, onClick: () => toggle() },
      n > 0 && { label: "清除全部勾選", icon: "x", onClick: () => set({ keys: [] }) },
    ]);
  };
  // A right-click on a row's name marks or unmarks that row.
  const labelMenu = (e) => {
    const rowEl = e.target.closest(".tl-label") && e.target.closest(".tl-row[data-shy]");
    if (!rowEl) return false;
    const key = rowEl.dataset.shy;
    const marked = now().keys.includes(key);
    const name = (rows.find((r) => r.key === key) || {}).name || "這條軌道";
    const extra = (more && more(key)) || [];
    openMenu(e, [
      ...extra,
      extra.length > 0 && { divider: true },
      { label: marked ? `「${name}」取消收起標記` : `「${name}」標記為收起軌道`, icon: "fold",
        onClick: () => set({ keys: toggleKey(now().keys, key) }) },
      { label: now().on ? "展開全部軌道" : "收起標記的軌道", hint: keyLabel("edit.shyToggle"), onClick: () => toggle() },
    ]);
    return true;
  };

  const n = count(shy);
  const buttons = html`<span class="tl-shy">
    <${IconButton} icon="fold" size=${16} active=${shy.on && n > 0} badge=${shy.on ? n : null}
      title=${`${shy.on && n ? `已收起 ${n} 條軌道，點一下全部展開` : n ? `收起勾選的 ${n} 條軌道`
        : "收起軌道：先勾選要收起的軌道"}（只影響時間軸）${keyHint("edit.shyToggle")}`}
      onClick=${(e) => toggle(e.currentTarget)} />
    <${IconButton} icon="chevron-down" size=${12} class="tl-shy-pick" title="勾選要收起的軌道"
      onClick=${(e) => menu(e.currentTarget)} />
  </span>`;
  return { shy, toggle, labelMenu, buttons };
}
