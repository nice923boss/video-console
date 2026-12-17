// Rebindable keyboard commands: each has its keys in every preset, and the viewer's own changes live in
// settings.ui.keymap = {preset, overrides: [[id, [combo, …]], …]} (a list, so a removed key stays removed
// through the server's dict merge). Views bind handlers by command id with useKeymap, so a rebind
// reaches them without code changes.
import { useEffect } from "./h.js";
import { getState, useStore } from "./store.js";
import { comboOf, useHotkeys } from "./keys.js";
import { comboLabel } from "../components/ui.js";

export const PRESETS = [
  { value: "default", label: "Video Console" },
  { value: "fcpx", label: "專業剪輯鍵位" },
];

export const PALETTE_GROUP = "指令面板";
export const GROUPS = ["全部頁面", PALETTE_GROUP, "剪輯", "分鏡", "素材庫", "對話框"];
const SCOPE_GROUP = { global: "全部頁面", edit: "剪輯", board: "分鏡", library: "素材庫", dialog: "對話框" };

// Chromium handles these before the page sees them, or ignores preventDefault on them.
export const RESERVED = new Set(["mod+t", "mod+w", "mod+n", "mod+shift+t", "mod+shift+n", "mod+shift+w",
  "mod+tab", "mod+shift+tab", "alt+f4"]);

// fcpx: keys in the Final Cut Pro preset when they differ (Command is Ctrl and Option is Alt on Windows).
const cmd = (scope, id, label, keys, fcpx = keys) => ({ scope, group: SCOPE_GROUP[scope], id, label, keys, fcpx });

const BUILT_IN = [
  cmd("global", "app.palette", "指令面板：搜尋指令、鏡頭與專案", ["mod+shift+p"]),
  cmd("global", "app.undo", "復原", ["mod+z"]),
  cmd("global", "app.redo", "重做", ["mod+shift+z", "mod+y"]),

  cmd("edit", "edit.play", "播放或暫停", ["space"]),
  cmd("edit", "edit.reverse", "倒著播放", ["j"], ["j", "shift+space"]),
  cmd("edit", "edit.stop", "停止", [], ["k"]),
  cmd("edit", "edit.forward", "往前播放", ["l"]),
  // Ctrl with the four arrows steps frames: left and right one, up and down ten (up is back, like the edit points).
  cmd("edit", "edit.prevFrame", "前一格", ["arrowleft", "mod+arrowleft"]),
  cmd("edit", "edit.nextFrame", "後一格", ["arrowright", "mod+arrowright"]),
  cmd("edit", "edit.back1s", "倒退 1 秒", ["shift+arrowleft"], []),
  cmd("edit", "edit.fwd1s", "前進 1 秒", ["shift+arrowright"], []),
  cmd("edit", "edit.back10f", "倒退 10 格", ["mod+arrowup"], ["shift+arrowleft", "mod+arrowup"]),
  cmd("edit", "edit.fwd10f", "前進 10 格", ["mod+arrowdown"], ["shift+arrowright", "mod+arrowdown"]),
  cmd("edit", "edit.prevEdit", "上一個剪接點（有選取片段時在它的軌道，沒有時在畫面軌）", ["arrowup"], ["arrowup", ";"]),
  cmd("edit", "edit.nextEdit", "下一個剪接點（有選取片段時在它的軌道，沒有時在畫面軌）", ["arrowdown"], ["arrowdown", "'"]),
  cmd("edit", "edit.prevCaption", "跳到上一個字幕邊緣（字幕的開頭或結尾）", ["shift+arrowup"]),
  cmd("edit", "edit.nextCaption", "跳到下一個字幕邊緣（字幕的開頭或結尾）", ["shift+arrowdown"]),
  cmd("edit", "edit.find", "搜尋字幕文字（Enter 下一個、Shift+Enter 上一個）", ["mod+f"]),
  cmd("edit", "edit.replace", "取代字幕文字（取代一個或全部取代）", ["mod+h"]),
  cmd("edit", "edit.start", "跳到開頭", ["home"]),
  cmd("edit", "edit.end", "跳到結尾", ["end"]),
  cmd("edit", "edit.loop", "開關循環播放", []),
  cmd("edit", "edit.mute", "預覽靜音或取消靜音", []),
  cmd("edit", "edit.showCaptions", "預覽畫面顯示或隱藏字幕", []),
  cmd("edit", "edit.safe", "顯示或隱藏安全框", []),
  cmd("edit", "edit.thirds", "顯示或隱藏三分構圖線", []),
  cmd("edit", "edit.compare", "開關調色前後對照", []),
  cmd("edit", "edit.fit", "切換畫面填滿（比例不同時裁切）", []),
  cmd("edit", "edit.program", "開啟節目畫面視窗", []),
  cmd("edit", "edit.fullscreen", "預覽全螢幕", []),
  cmd("edit", "edit.split", "在播放頭分割片段", ["alt+b"], ["mod+b"]),
  cmd("edit", "edit.splitAll", "在播放頭分割所有軌道", ["alt+shift+b"], ["mod+shift+b"]),
  cmd("edit", "edit.closeSlideGap", "縮短換頁停頓：從播放頭剪到下一張投影片開頭，所有軌道往前補，字幕接齊", ["w"]),
  cmd("edit", "edit.trimStart", "向左裁剪（刪掉播放頭前面的部分）", ["f1"], ["alt+["]),
  cmd("edit", "edit.trimEnd", "向右裁剪（刪掉播放頭後面的部分）", ["f3"], ["alt+]"]),
  cmd("edit", "edit.trimJoinStart", "字幕向左裁剪，前一句結尾接到播放頭", ["shift+f1"]),
  cmd("edit", "edit.trimJoinEnd", "字幕向右裁剪，後一句開頭接到播放頭", ["shift+f3"]),
  cmd("edit", "edit.splitCaptionText", "字幕文字框：游標後面的文字拆成下一句，時間切在播放頭", ["alt+enter"]),
  cmd("edit", "edit.mergeCaptionText", "字幕文字框或時間軸選取的字幕：這句合併到上一句結尾，時間延長到這句結尾", ["mod+enter"]),
  cmd("edit", "edit.moveCaptionTail", "字幕文字框：游標後面的文字移到下一句開頭，時間切在播放頭", ["alt+shift+enter"]),
  cmd("edit", "edit.moveCaptionHead", "字幕文字框：游標前面的文字移到上一句結尾，時間切在播放頭", ["mod+shift+enter"]),
  cmd("edit", "edit.toolSelect", "選擇模式", ["a"]),
  cmd("edit", "edit.toolBlade", "分割模式：點片段就在點的位置切開", ["b"]),
  cmd("edit", "edit.toolTrim", "修剪模式：滾動剪接點、滑動內容、滑移鏡頭", ["t"]),
  cmd("edit", "edit.toolRange", "範圍選取：在軌道上拖曳一次選出區域與片段，選完回到原本的模式", ["r"]),
  cmd("edit", "edit.muteRange", "區域靜音：選取片段在區域內的聲音降到無聲（加四個音量關鍵幀）", ["s"]),
  cmd("edit", "edit.slipBack", "滑動內容：入點與出點往前一格（片段位置與長度不變）", ["mod+alt+arrowleft"]),
  cmd("edit", "edit.slipForward", "滑動內容：入點與出點往後一格（片段位置與長度不變）", ["mod+alt+arrowright"]),
  cmd("edit", "edit.slipBack10", "滑動內容：入點與出點往前 10 格（片段位置與長度不變）", ["mod+alt+shift+arrowleft"]),
  cmd("edit", "edit.slipForward10", "滑動內容：入點與出點往後 10 格（片段位置與長度不變）", ["mod+alt+shift+arrowright"]),
  cmd("edit", "edit.liftUp", "把鏡頭移到上層軌（原位留空白）", ["mod+alt+arrowup"]),
  cmd("edit", "edit.dropDown", "把上層軌的片段移回畫面軌", ["mod+alt+arrowdown"]),
  cmd("edit", "edit.toggleEnabled", "啟用或停用選取的片段", ["v"]),
  cmd("edit", "edit.overlayFull", "上方軌片段滿版開關（關掉回到原本的位置、大小、裁剪與旋轉）", ["alt+shift+f"]),
  cmd("edit", "edit.addCaption", "在播放頭新增字幕", ["alt+c"]),
  cmd("edit", "edit.extendCaption", "選取的字幕延長到下一句的開頭；上方軌的圖片、靜幀片段延長到同軌下一段，後面沒有就到影片結尾", ["e"]),
  cmd("edit", "edit.joinCloseCaptions", "接上靠近的字幕：整列相距不到 0.5 秒的字幕接到下一句的開頭（選取字幕所在的列，沒選就是字幕列）", ["shift+e"]),
  cmd("edit", "edit.extendAllCaptions", "整列字幕延長到下一句的開頭（選取字幕所在的列，沒選就是字幕列）", []),
  cmd("edit", "edit.importSrt", "匯入 SRT 字幕", []),
  cmd("edit", "edit.importBilingual", "匯入雙語字幕", []),
  cmd("edit", "edit.transcribe", "語音轉字幕：選取鏡頭或播放頭所在鏡頭的原聲", []),
  cmd("edit", "edit.addAudio", "在播放頭加入音訊", []),
  cmd("edit", "edit.mergeAudio", "合併音軌", []),
  cmd("edit", "edit.addAdjust", "在播放頭加入調整圖層", []),
  cmd("edit", "edit.markerAdd", "在播放頭新增標記", ["m"]),
  cmd("edit", "edit.markerColor", "切換播放頭處標記的顏色", ["alt+m"], []),
  cmd("edit", "edit.markerNext", "跳到下一個標記", ["f8"], []),
  cmd("edit", "edit.markerPrev", "跳到上一個標記", ["f7"], []),
  cmd("edit", "edit.chapters", "複製 YouTube 章節", []),
  cmd("edit", "edit.volumeUp", "選取片段音量加 1dB", ["mod+."], []),
  cmd("edit", "edit.volumeDown", "選取片段音量減 1dB", ["mod+,"], []),
  cmd("edit", "edit.meters", "顯示或隱藏音量表", ["mod+shift+8"]),
  cmd("edit", "edit.bin", "顯示或隱藏素材清單", ["mod+shift+1"]),
  cmd("edit", "edit.scopes", "顯示或隱藏示波器", ["mod+shift+7"]),
  cmd("edit", "edit.chat", "顯示或隱藏 AI 助理", ["mod+shift+9"]),
  cmd("edit", "edit.multicam", "顯示或隱藏多機位", ["mod+shift+2"]),
  cmd("edit", "edit.markIn", "設定區域入點", ["i"]),
  cmd("edit", "edit.markOut", "設定區域出點", ["o"]),
  cmd("edit", "edit.rangeFromClip", "以選取片段設定區域", ["shift+x"], ["x"]),
  cmd("edit", "edit.playRange", "播放區域（入點到出點）", ["shift+enter"], ["/"]),
  cmd("edit", "edit.clearRange", "清除區域", ["alt+x"]),
  cmd("edit", "edit.freeze", "定格：在播放頭插入 5 秒靜止畫面", ["alt+f"]),
  cmd("edit", "edit.detachAudio", "分離或還原鏡頭的原聲", ["mod+shift+s"], []),
  cmd("edit", "edit.reverseClip", "倒放選取的鏡頭", ["alt+r"], []),
  cmd("edit", "edit.stabilize", "防抖：開啟選取鏡頭或播放頭所在鏡頭的防抖（已防抖就不變）", ["alt+a"]),
  cmd("edit", "edit.unstabilize", "取消防抖：選取鏡頭或播放頭所在鏡頭改回原始影片", []),
  cmd("edit", "edit.autoStabilize", "自動防抖：量每段實際用到範圍的晃動，只有達門檻的鏡頭與上層片段才防抖", []),
  cmd("edit", "edit.autoBalance", "自動白平衡與曝光：選取鏡頭或播放頭所在鏡頭", []),
  cmd("edit", "edit.autoWb", "自動白平衡：選取鏡頭或播放頭所在鏡頭", []),
  cmd("edit", "edit.autoExposure", "自動曝光：選取鏡頭或播放頭所在鏡頭", []),
  cmd("edit", "edit.pictureHidden", "隱藏或顯示鏡頭的分鏡畫面（原聲保留）", []),
  cmd("edit", "edit.speed", "變速：設定選取鏡頭、上方軌影片片段或音訊片段的速度", ["mod+r"]),
  cmd("edit", "edit.speedCurve", "曲線變速", ["shift+b"], []),
  cmd("edit", "edit.keyframePanel", "顯示或隱藏關鍵幀面板", ["mod+k"], []),
  cmd("edit", "edit.keyframeAdd", "在播放頭添加關鍵幀", ["k"], ["alt+k"]),
  cmd("edit", "edit.group", "組合", ["alt+g"], []),
  cmd("edit", "edit.compound", "新建複合片段", ["mod+shift+g"], ["alt+g"]),
  cmd("edit", "edit.uncompound", "解除複合片段", ["alt+shift+g"], ["mod+shift+g"]),
  cmd("edit", "edit.precompose", "預合成", ["alt+e"], []),
  cmd("edit", "edit.zoomIn", "放大時間軸", ["f6"], ["mod+="]),
  cmd("edit", "edit.zoomOut", "縮小時間軸", ["f5"], ["mod+-"]),
  cmd("edit", "edit.zoomFit", "時間軸符合視窗寬度", ["shift+z"]),
  cmd("edit", "edit.trackTaller", "增高軌道", ["+"], []),
  cmd("edit", "edit.trackShorter", "降低軌道", ["_"], []),
  cmd("edit", "edit.snap", "開關磁吸對齊", ["n"]),
  cmd("edit", "edit.link", "開關連動上下軌", ["shift+n"]),
  cmd("edit", "edit.watch", "開始或結束觀看模式", []),
  cmd("edit", "edit.shyToggle", "收起或展開標記的軌道（Shy，只影響時間軸）", ["shift+h"]),
  cmd("edit", "edit.cut", "剪下選取的片段（先變淡做記號，播放頭移到要放的位置按貼上才移過去）", ["mod+x"]),
  cmd("edit", "edit.copy", "複製選取的片段", ["mod+c"]),
  cmd("edit", "edit.paste", "在播放頭貼上（鏡頭插在播放頭所在鏡頭之後）", ["mod+v"]),
  cmd("edit", "edit.copyAttrs", "複製屬性：鏡頭的畫面（隱藏畫面、變換、裁剪、調色、遮罩、去背、背景圖等）與聲音，音訊片段的聲音，上方畫面的位置、滿版縮小與底色等", ["mod+shift+c"]),
  cmd("edit", "edit.pasteAttrs", "把複製的屬性貼到選取的鏡頭、音訊片段或上方畫面", ["mod+shift+v"]),
  cmd("edit", "edit.resetAttrs", "重設屬性：列出選取片段調整過的屬性，勾選的恢復成預設值", ["mod+alt+x"], ["mod+shift+x"]),
  // On an R range these two cut it out; without one they do the plain delete ("fallback": sharing its keys is no clash).
  { ...cmd("edit", "edit.rangeCutClips", "區域刪除：選取的片段在 R 區域入點與出點切開，刪掉區域內那段（留空白；鏡頭原聲改成靜音），沒有區域時同刪除", ["backspace"]), fallback: "edit.delete" },
  { ...cmd("edit", "edit.rangeCutAll", "區域剪掉畫面：所有軌道在 R 區域入點與出點分割（同分割所有軌道），再刪掉區域內的鏡頭，沒有區域時同刪除", ["delete"]), fallback: "edit.delete" },
  cmd("edit", "edit.delete", "刪除選取的片段", ["delete", "backspace", "f2"], ["delete", "backspace"]),
  cmd("edit", "edit.rippleDelete", "漣漪刪除（後面的片段往前補位）", ["shift+delete", "shift+backspace"]),
  cmd("edit", "edit.deselect", "取消選取片段", ["escape"]),
  cmd("edit", "edit.pickCaption", "選取播放頭位置的字幕，文字游標進字幕文字框（Esc 回到時間軸；再按換下一條字幕軌）", ["1"]),
  cmd("edit", "edit.pickUpper", "選取播放頭位置的上層軌片段（投影片、子母畫面、調整圖層；再按換下一條）", ["2"]),
  cmd("edit", "edit.pickVideo", "選取播放頭位置的鏡頭（畫面軌）", ["3"]),
  cmd("edit", "edit.pickAudio", "選取播放頭位置的聲音片段（原聲、配音、音訊；再按換下一條）", ["4"]),
  cmd("edit", "edit.trackUp", "改選上方軌道在播放頭位置的片段", ["alt+arrowup"]),
  cmd("edit", "edit.trackDown", "改選下方軌道在播放頭位置的片段（沒有選取時從最上面一條開始）", ["alt+arrowdown"]),

  cmd("board", "board.add", "新增鏡頭", ["n"]),
  cmd("board", "board.image", "選取的鏡頭生圖", ["g"]),
  cmd("board", "board.video", "選取的鏡頭生影片", ["v"]),
  cmd("board", "board.preview", "預覽鏡頭", ["space"]),
  cmd("board", "board.duplicate", "複製選取的鏡頭", ["mod+d"]),
  cmd("board", "board.delete", "刪除選取的鏡頭", ["delete", "backspace"]),
  cmd("board", "board.selectAll", "全選", ["mod+a"]),
  cmd("board", "board.deselect", "取消多選", ["escape"]),
  cmd("board", "board.left", "焦點往左", ["arrowleft"]),
  cmd("board", "board.right", "焦點往右", ["arrowright"]),
  cmd("board", "board.up", "焦點往上", ["arrowup"]),
  cmd("board", "board.down", "焦點往下", ["arrowdown"]),
  cmd("board", "board.first", "跳到第一個鏡頭", ["home"]),
  cmd("board", "board.last", "跳到最後一個鏡頭", ["end"]),
  cmd("board", "board.moveBack", "把鏡頭往前移", ["mod+arrowleft"]),
  cmd("board", "board.moveForward", "把鏡頭往後移", ["mod+arrowright"]),
  cmd("board", "board.sequence", "選取的鏡頭放入或移出輸出序列", []),
  cmd("board", "board.print", "列印分鏡表", []),

  cmd("library", "library.preview", "預覽", ["space", "enter"]),
  cmd("library", "library.favorite", "加入或取消收藏", ["f"]),
  cmd("library", "library.rename", "重新命名", ["f2"]),
  cmd("library", "library.delete", "移除素材", ["delete", "backspace"]),
  cmd("library", "library.prev", "選前一個", ["arrowleft"]),
  cmd("library", "library.next", "選後一個", ["arrowright"]),
  cmd("library", "library.first", "選第一個", ["home"]),
  cmd("library", "library.last", "選最後一個", ["end"]),
  cmd("library", "library.deselect", "取消選取", ["escape"]),
  cmd("library", "library.selectAll", "全選", ["mod+a"]),
  cmd("library", "library.import", "匯入檔案", []),

  // Inside dialogs (UI-05); bound with useDialogKeys.
  cmd("dialog", "dialog.close", "關閉對話框或選單", ["escape"]),
  cmd("dialog", "dialog.confirm", "送出或套用（文字輸入框、AI 潤飾結果、劇本匯入；單行輸入框也可按 Enter）", ["mod+enter"]),
  cmd("dialog", "dialog.prev", "預覽視窗：上一張", ["arrowleft"]),
  cmd("dialog", "dialog.next", "預覽視窗：下一張", ["arrowright"]),
  cmd("dialog", "dialog.info", "預覽視窗：顯示或隱藏資訊", ["i"]),
];

const registry = new Map(BUILT_IN.map((c) => [c.id, c]));

// Command palette entries that can take a key too: [{id, label, keys?}].
export function defineCommands(list) {
  for (const c of list) {
    const keys = c.keys || [];
    registry.set(c.id, { scope: "global", group: PALETTE_GROUP, id: c.id, label: c.label, keys, fcpx: keys });
  }
}

export const allCommands = () => [...registry.values()];
export const commandOf = (id) => registry.get(id);

export const selectKeymap = (s) => (s.settings && s.settings.ui && s.settings.ui.keymap) || null;

const validOverride = (o) => Array.isArray(o) && typeof o[0] === "string" && Array.isArray(o[1])
  && o[1].every((k) => typeof k === "string" && k);

// raw: settings.ui.keymap → {preset, overrides: Map(id → combos)}.
export function readKeymap(raw = selectKeymap(getState())) {
  const preset = raw && raw.preset === "fcpx" ? "fcpx" : "default";
  const overrides = new Map(raw && Array.isArray(raw.overrides) ? raw.overrides.filter(validOverride) : []);
  return { preset, overrides };
}

export const presetKeys = (c, preset) => (preset === "fcpx" ? c.fcpx : c.keys);

export function keysOf(id, km = readKeymap()) {
  if (km.overrides.has(id)) return km.overrides.get(id);
  const c = registry.get(id);
  return c ? presetKeys(c, km.preset) : [];
}

export const keyLabel = (id) => {
  const k = keysOf(id)[0];
  return k ? comboLabel(k) : "";
};

// "按 Ctrl+Z " for sentences about undoing, following the undo key in use, or the toolbar button without one.
export const undoKeyText = () => {
  const k = keyLabel("app.undo");
  return k ? `按 ${k} ` : "按上方的復原鈕";
};

// Foot of a clip's properties, like "Delete 刪除，Esc 回到鏡頭屬性", read from the keys in use.
export const clipKeysHint = (verb) => [[keyLabel("edit.delete"), verb], [keyLabel("edit.deselect"), "回到鏡頭屬性"]]
  .filter(([k]) => k).map(([k, v]) => `${k} ${v}`).join("，");

// "Ctrl+Enter 儲存" for a dialog hint, following the confirm key in use, or nothing without one.
export const confirmKeyText = (verb) => {
  const k = keyLabel("dialog.confirm");
  return k ? `${k} ${verb}` : "";
};

// Tooltip suffix like "（Ctrl+B）", or nothing when the command has no key.
export const keyHint = (id) => {
  const label = keyLabel(id);
  return label ? `（${label}）` : "";
};

// An open dialog hides the page keys, so dialog keys only meet each other.
const overlaps = (a, b) => a === b || (a !== "dialog" && b !== "dialog" && (a === "global" || b === "global"));

// Other commands on the same key that can be active at the same time.
export function conflictsOf(id, combo, km) {
  const self = registry.get(id);
  return allCommands().filter((o) => o.id !== id && overlaps(self.scope, o.scope) && keysOf(o.id, km).includes(combo)
    && o.fallback !== id && self.fallback !== o.id);
}

// When several commands on screen share a key, a page's own command beats an app-wide one, and
// otherwise the one listed first in the shortcut settings wins.
let order = null; // id -> position in the registry, rebuilt when palette commands are added
function rank(id) {
  if (!order || order.size !== registry.size) order = new Map([...registry.keys()].map((k, i) => [k, i]));
  const c = registry.get(id); // a handler for an id nobody registered never has a key anyway
  return c ? (c.scope === "global" ? registry.size : 0) + order.get(id) : 2 * registry.size;
}
export const winnerOf = (ids) => ids.reduce((a, b) => (rank(b) < rank(a) ? b : a));

const mounted = new Map(); // command id -> how many mounted useKeymap callers bind it
function takerOf(combo, km) {
  const ids = [...mounted].filter(([id, n]) => n > 0 && keysOf(id, km).includes(combo)).map(([id]) => id);
  return ids.length ? winnerOf(ids) : null;
}

// handlers: {commandId: fn | {fn, allowInInput}}. Reading the keymap from the store re-renders the
// caller after a rebind, which hands useHotkeys the new map. Each caller is its own hotkey layer, so a
// key shared with a command in another layer passes through unless this command is the one that wins.
export function useKeymap(handlers, opts) {
  const km = readKeymap(useStore(selectKeymap));
  const ids = Object.keys(handlers).sort((a, b) => rank(a) - rank(b));
  const active = !opts || opts.active !== false;
  useEffect(() => {
    if (!active) return undefined;
    for (const id of ids) mounted.set(id, (mounted.get(id) || 0) + 1);
    return () => { for (const id of ids) mounted.set(id, mounted.get(id) - 1); };
  }, [active, ids.join()]);
  const map = {};
  for (const id of ids) {
    const handler = handlers[id];
    const fn = typeof handler === "function" ? handler : handler.fn;
    for (const combo of keysOf(id, km)) {
      if (map[combo]) continue;
      const guarded = (e) => (takerOf(combo, km) === id ? fn(e) : false);
      map[combo] = typeof handler === "function" ? guarded : { ...handler, fn: guarded };
    }
  }
  useHotkeys(map, opts);
}

// A bare printable key types into a text box, so as a dialog key it never fires while typing.
const printable = (combo) => combo === "space" || /^(shift\+)?.$/.test(combo);

// Keys inside a dialog (UI-05). handlers: {commandId | combo: fn | {fn, allowInInput}}; a command id
// follows the keymap, a plain combo (list navigation) is fixed and wins a shared key. Among commands a
// shared key goes to the one listed first in the shortcut settings.
export function useDialogKeys(handlers, opts) {
  const km = readKeymap(useStore(selectKeymap));
  const map = {};
  for (const c of allCommands()) {
    const handler = handlers[c.id];
    if (!handler) continue;
    for (const combo of keysOf(c.id, km)) {
      if (!map[combo]) map[combo] = typeof handler === "function" || !printable(combo) ? handler : handler.fn;
    }
  }
  for (const [combo, handler] of Object.entries(handlers)) if (!registry.has(combo)) map[combo] = handler;
  useHotkeys(map, opts);
}

// Whether a key pressed in a text box is one of command id's keys; a bare printable key types there instead.
export const isTextKey = (e, id) => {
  const combo = comboOf(e);
  return !printable(combo) && keysOf(id).includes(combo);
};

// Whether a key pressed in a dialog's text box is the confirm key.
export const isConfirmKey = (e) => isTextKey(e, "dialog.confirm");
