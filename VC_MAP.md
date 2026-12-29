# VC 檔案地圖（先讀這份，不要掃描整個專案）

給其他專案的 Claude 或腳本用：讀完這份就知道要開哪個檔、怎麼操作 Video Console（VC）。
路徑都從 VC 資料夾算起（預設 `F:\AI Project\Video Console`，有設環境變數 `VC_ROOT` 時以它為準）。

## 1. 搜尋前先看

`data/` 有數百 GB 影片素材，`dist/` 是打包成品。**在根目錄跑 `grep -r`、`find`、`Get-ChildItem -Recurse` 會卡住。**

| 要做的事 | 做法 |
|---|---|
| 找程式或文件內容 | `git -C "F:/AI Project/Video Console" grep -n "關鍵字"`（只搜原始碼與文件，約 1 秒） |
| 沒有 git 時 | 只搜 `app/vc`、`app/web/js`、`docs`、`tools`、`claude` |
| 找某個專案的資料 | 用 API（`vc.projects()`、`vc.project(pid)`），不要搜 `data/projects` |
| 不要遞迴掃描 | `data/`、`dist/`、`build/`、`.git/` |

很長的檔不要整份讀，先列標題再讀需要的一節：

```bash
cd "F:/AI Project/Video Console"
grep -nE '^#{2,3} ' docs/API.md                          # 列章節與行號
awk '/^## 7\. /{p=1;print;next} /^## /{p=0} p' docs/API.md   # 只讀第 7 節
```

適用：`docs/API.md`、`docs/使用說明.md`、`GAPS.md`、`README.md`。

## 2. 想做什麼，看哪裡

「API 節」指 `docs/API.md` 的章節編號。

| 想做的事 | 看這裡 | 用法重點 |
|---|---|---|
| 用程式操作 VC | `tools/vc_client.py`、API 1 節 | 只用標準庫，VC 沒開會自動在背景啟動，見第 3 節 |
| 確認 VC 能不能用 | `python tools/vc_client.py status --no-stt` | 列出版本、ffmpeg、各元件狀態；VC 沒開會啟動它 |
| 專案有哪些欄位 | API 2 節；範圍與上限在 `app/vc/opfields.py` | 鏡頭、版本、字幕、人物、上層畫面、聲音、調整圖層 |
| 新增或修改鏡頭、字幕、人物、軌道 | API 3 節（op 一覽 3.1） | `vc.ops(pid, [...])` |
| 分割、裁剪、定格、放素材、靜音、字卡 | API 3.7 節，實作在 `app/vc/edits.py` | 先 `vc.timeline(pid)`，再 `vc.edit(pid, 指令, ...)` |
| 防抖 | API 3.7.1、3.7.2 | `vc.stabilize`、`vc.auto_stabilize` |
| 多機位 | API 3.7.3、3.8.2 | 工作 `mcsync`、`camcolor` |
| 白平衡、曝光、調色 | API 3.8 | `vc.analyze`、`vc.auto_color` |
| 匯入影片、圖片、聲音 | API 4 節 | `vc.upload`，要等 `ingest` 工作完成 |
| 圖片、影片放到上層（疊在畫面上） | API 3.7 節 `place` 列 | 先上傳到素材庫，再 `vc.edit(pid, "place", media=素材id, layer="new", at=秒)`；上傳的 `target=overlay` 是更換既有片段的檔案，不是新增 |
| 只用影片的聲音（不加畫面、不改序列長度） | API 3.7 節 `place` 列、4 節 `soundOnly` 列 | 先上傳到素材庫，再 `vc.edit(pid, "place", media=素材id, at=秒, track=音軌代號, soundOnly=True)`；不留影片時上傳網址加 `soundOnly=1&track=1&start=秒` |
| 音樂、音效 | API 4 節 SoundVault 段、`app/vc/soundvault.py` | 搜尋 `GET /api/soundvault/assets?q=&kind=music`（音效用 `sfx`），放上時間軸 `POST /api/projects/{pid}/soundvault?id=&start=秒`；位址在「引擎」頁的「音效庫」設定 |
| p5 動畫字卡連結、改字重算 | API 4.1 節 | `vc.link_p5`、工作 `p5render` |
| 配音（VoAI、Audio8Voice） | 本檔第 4 節 | 工作 `voice` |
| 語音轉字幕、雙語字幕、對齊、KTV | API 6 節 | `transcribe`、`vc.bilingual`、`vc.align`、工作 `lyrics` |
| 生圖、生影片、放大 | API 5 節；範本在 `app/workflows/` | 工作 `image`、`video`、`upscale`、`upscalevideo` |
| 圖片加運鏡 | API 5 節 `kenburns` 列 | 工作 `kenburns` |
| 素材夾（影片的腳本、工具、算圖結果放哪裡） | API 7.1 節，實作在 `app/vc/materials.py` | 建專案時就填：`vc.create_project(..., materials=路徑)`；微調舊專案先 `vc.materials(pid)`，用裡面原本的檔案接著做 |
| 專案放在外接硬碟、切換資料位置 | API 1.4 節，實作在 `app/vc/datadir.py` | `vc.data_location()` 看目前讀哪裡，`vc.switch_data(路徑)` 切換（會重新啟動 VC，使用者要求時才做），空字串切回本機 |
| 輸出、打包、輸出前檢查 | API 7 節 | `vc.export(pid, ...)`、`GET .../export-check`；使用者要求時才輸出。備份含素材夾：`vc.job("package", pid, payload={"fullBackup": True, "includeVideos": True, "includeMaterials": True})` |
| 輸出或其他工作失敗 | `vc.wait` 丟出的訊息，再看 `data/logs/app.log` 最後幾百行 | 工作紀錄用 `GET /api/jobs/{id}` 查 |
| 劇本轉分鏡 | `claude/skills/script-to-vc-storyboard/SKILL.md` | 匯入格式與檢查腳本都在裡面 |
| 剪訪談影片 | `claude/skills/interview-video-edit/SKILL.md` | 含整套流程腳本 |
| 客戶審稿、修改意見 | `docs/使用說明.md` 搜「審稿」；API 9 節 `revisions` 列 | 套修改前先 `duplicate` 專案，原版不動 |
| 完整端點清單 | API 9 節 | 工作種類看 API 5 節 |
| 介面怎麼操作、快捷鍵 | `docs/使用說明.md` | APP 內「說明」頁就是這份 |
| 某功能的限制、沒驗證的部分 | `git grep -n "功能名" -- GAPS.md` | 依功能分節 |
| 新電腦安裝、設定 | `docs/CLAUDE_SETUP.md`、`README.md` | |

## 3. 最短操作範例

```python
import sys
sys.path.insert(0, r"F:\AI Project\Video Console\tools")
from vc_client import VC

vc = VC()                                            # 沒開時自動在背景啟動
p = vc.create_project("專案名稱", 1920, 1080, 30,
                      materials=r"F:\Downloads\VC\vc-my-film")  # 素材夾一定要填，不存在會建立
pid, shot = p["id"], p["shots"][0]["id"]             # 新專案有一個空白鏡頭
vc.wait(vc.upload(pid, r"D:\a.mp4", shot=shot)["id"])   # 匯入成第一個鏡頭
vc.wait(vc.job("transcribe", pid, shot)["id"])          # 語音轉字幕
print(vc.timeline(pid)["clips"])                     # 每個鏡頭的位置
vc.edit(pid, "split", t=12.5)                        # 在 12.5 秒分割
vc.ops(pid, [{"op": "marker.add", "item": {"id": "mk_abc1234567", "start": 3.0}}], label="加標記")
print(vc.project_dir(pid))                           # 專案資料夾（依目前的資料位置，不要自己組路徑）
```

其他方法：`projects`、`project`、`materials`、`set_materials`、`data_location`、`switch_data`、`srt`、`docx_text`、`get`、`post`、`delete`。沒有包成方法的端點用 `vc.get("/api/...")`、`vc.post("/api/...", {...})`。

規則：

- **改專案只走 API**，不要直接寫 `project.json`（伺服器有快取，直接改會被覆蓋）。讀也優先用 API。
- **建立專案時填素材夾**（`materials=`），之後做的腳本、工具、算圖結果都放在裡面；使用者打包備份時才能一起帶走。
- 微調既有專案先看 `vc.materials(pid)`：`exists` 是 true 就到 `folder` 裡找原本的腳本接著改，不要重寫。
- 會改變鏡頭位置或長度的修改包成 `{"op": "linked", "ops": [...]}`，字幕、配音、上層畫面才會跟著移動。
- 一次 `vc.ops` 是一個復原步驟，相關修改放同一次。
- 新項目的 id 由呼叫端產生，格式 `^[a-z]{1,3}_[a-z0-9]{6,24}$`，例如 `c_` 加 10 碼小寫英數。
- 時間單位是秒：字幕 `start`／`end` 是時間軸時間，鏡頭 `trimIn`／`trimOut` 是原始影片時間。
- 上傳、轉字幕、配音、輸出都是背景工作，用 `vc.wait(job["id"])` 等完成；失敗會丟出例外。
- 不用用戶端時：位址讀 `data/run/server.json`（預設 `http://127.0.0.1:8790`），POST、PUT、DELETE 要帶標頭 `X-VC: 1`。
- 刪專案、清垃圾桶、`purge` 前先問使用者。

## 4. 配音

引擎有兩種：Audio8Voice（本機，人物不填 `engine` 就用它）、VoAI（雲端，人物填 `"engine": "voai"`，要金鑰）。實作在 `app/vc/voice.py`、`app/vc/api/voice.py`；設定畫面是「引擎」頁的「配音」，前端 `app/web/js/views/engines-voice.js`。

| 查什麼 | 怎麼查 |
|---|---|
| 本機引擎有沒有開 | `GET /api/voice/status`；啟動用 `POST /api/voice/start` |
| 本機聲音清單 | `GET /api/voice/voices` |
| VoAI 可用的模型、講者、風格 | `GET /api/voice/voai`（加 `?refresh=1` 重抓），看 `models[].version`、`models[].speakers[].name`、`.styles` |
| VoAI 金鑰有沒有設 | `GET /api/voice/voai` 的 `configured`；金鑰由使用者在「配音」頁貼上，程式讀不到明文 |

步驟是加人物、字幕指定人物、送工作：

```python
vc.ops(pid, [
    {"op": "cast.add", "item": {"id": "r_narrator01", "name": "旁白", "engine": "voai",
        "voice": "雨榛", "voiceName": "雨榛", "style": "聊天", "model": "Neo", "speed": 1.0, "volume": 1.0}},
    {"op": "caption.add", "item": {"id": "c_line000001", "start": 0, "end": 3,
        "text": "畫面上的字", "say": "念出來的字（可省略）", "speaker": "r_narrator01"}},
], label="加旁白")
vc.wait(vc.job("voice", pid, payload={"captionId": "c_line000001"})["id"])
```

- `voice`、`style`、`model` 填上表查到的值；本機引擎的 `voice` 填聲音清單的代號。
- 多句連成一段念：payload 加 `"through": 最後一句字幕 id`（同一人物，最多 40 句、1000 字）。
- VoAI 語速 0.5～1.5；停頓、音高等欄位只有本機引擎用，見 `app/vc/opfields.py` 的 `CAST_FIELDS`。

## 5. 資料放在哪裡（`data/`，可用環境變數 `VC_DATA_DIR` 改位置）

使用者可能把專案切換到外接硬碟：`projects/`、`trash/`、`exports/`、`jobs.json`、`costs.json`、`style-library.json` 在 `vc.data_location()["current"]` 底下，其餘永遠在 `data/`。

| 路徑 | 內容 |
|---|---|
| `settings.json` | 設定；預設值與每個鍵的說明在 `app/vc/settings.py`，讀寫用 `GET`／`PUT /api/settings` |
| `secrets.json` | 加密金鑰，讀不出明文；用 `GET /api/secrets` 看有沒有設定 |
| `run/server.json` | 執行中的位址 |
| `data-location.json` | 切換過資料位置時才有，記住目前選擇與用過的位置 |
| `jobs.json`、`costs.json`、`style-library.json` | 工作佇列、雲端費用、風格庫 |
| `logs/app.log` | 出錯時先看這裡（讀最後幾百行即可） |
| `projects/<pid>/project.json` | 專案內容（只讀） |
| `projects/<pid>/media/` | `import/` 匯入的檔、`takes/` 鏡頭版本、`thumbs/` 縮圖與波形、`clean/` 人聲處理檔、`cache/` 暫存 |
| `projects/<pid>/history/`、`docs/`、`reviews/`、`revisions/` | 版本紀錄、專案文件、審稿包、客戶意見 |
| `projects/<pid>/materials/` | 匯入備份時還原的素材夾；原路徑還在時專案仍用原路徑，看 `vc.materials(pid)` 的 `folder` |
| `exports/` | 共用輸出資料夾；設定 `export.folder` 或專案設定 `exportFolder` 可改到別處 |
| `trash/`、`tools/`、`workflows/` | 刪除的專案、VC 裝的 ffmpeg 等工具、匯入的 ComfyUI 範本 |

常用設定鍵：`voice.url`、`voice.folder`、`soundvault.url`、`stt.folder`、`stt.python`、`comfy.servers`、`routes`（生成路由）、`llm`、`export`、`captionStyles`（共用字幕樣式）、`glossary`（用語詞庫）、`notify`。

VC 以外的位置：

- 影片的腳本、素材、工具：`F:\Downloads\VC\vc-<英文代號>\`，新影片也建在這裡。某個專案用哪個資料夾，看專案設定 `materialFolder`（`vc.materials(pid)`）；舊專案可能還沒填。找做法時只列這一層資料夾名稱，再進相近的那個看。
- 搭配工具（和 VC 同一層）：`..\Speech-to-subtitle`（轉字幕）、`..\Audio8Voice`（本機配音）、`..\SoundVault`（音樂音效）。

## 6. 原始碼位置（要改 VC 時）

每個 `app/vc/*.py` 開頭的說明都寫了用途，先看前 20 行再決定要不要讀完。

| 範圍 | 檔案（`app/vc/`） |
|---|---|
| 啟動與伺服器 | `../main.py`、`app`、`server`、`paths`、`datadir`（切換資料位置、拔除退回）、`settings`、`secrets`、`events`、`tray`；版本號在 `__init__` |
| HTTP 路由 | `api/`：依功能分檔，找端點用 `git grep -n "/api/路徑" -- app/vc/api` |
| 專案存檔與修改 | `store`、`ops`、`opfields`、`edits`、`linked`、`sequence`、`twins` |
| 背景工作 | `jobs`（佇列）、`localjobs`（ffmpeg 類）、`runners`（生成類） |
| 匯入與素材 | `takes`、`media`、`originals`、`logcolor`、`lowres`、`audioproxy`、`borrow` |
| 字幕 | `captions`、`stt`、`align`、`bilingual`、`lyrics`、`ktv`、`karaoke`、`glossary`、`title_templates` |
| 配音與聲音 | `voice`、`voicefix`、`voiceclean`、`compressor`、`declip`、`duck`、`mute`、`soundvault` |
| 畫面 | `transform`、`overlayshape`、`keyframes`、`grade`、`autocolor`、`camcolor`、`shake`、`gyro`、`masktrack`、`erase`、`multicam`、`mcsync`、`personlayer`、`namecard`、`p5src`、`p5render` |
| 輸出與打包 | `export`、`segments`、`framegrid`、`exportcheck`、`exportdir`、`flashframes`、`package`、`unpack`、`materials`（素材夾） |
| 劇本與審稿 | `script`、`beats`（拆分鏡）、`scriptsync`、`storyboard`、`review`、`review_pack`、`review_kit/`、`revisions`、`revision_report` |
| 生成與 AI | `comfy/`、`providers/`、`llm`、`agent`、`costs`；內建範本 `../workflows/*.json` |

| 前端 | 位置（`app/web/`） |
|---|---|
| 各頁面 | `js/views/`：`home` 首頁、`board` 分鏡、`edit` 剪輯、`library` 素材庫、`queue` 佇列、`engines-*` 引擎、`settings*` 設定、`help` 說明 |
| 元件 | `js/components/`：`tl-*` 時間軸、`player*` 預覽、`insp-*` 檢查器、`*-panel` 各面板（`grade-panel` 調色、`stab-panel` 防抖、`transform-panel` 變換、`voice-panel` 配音） |
| 多選與複製貼上 | `js/components/`：`tl-marquee` 框選、`tl-mix-sel` 不同種類一起選、`mix-panel` 右側清單、`tl-clipboard` 剪貼簿；`js/lib/`：`paste-set` 整組貼上、`paste-borrow` 跨專案帶素材、`caption-paste` 字幕樣式與軌道 |
| 計算邏輯 | `js/lib/`（`data-location` 切換資料位置）；開頭寫 mirror of 的檔有同名後端，兩邊要一起改 |
| 對話框、樣式 | `js/dialogs/`、`css/` |

其他：`tests/`（只在本機，`python -m pytest tests/test_<功能>.py` 跑單一檔）、`packaging/build_exe.py`（打包）、`CLAUDE.md`（開發規則，改 VC 前必讀）、`docs/改進進度.md` 等計畫文件（開發紀錄，操作 VC 不用讀）。
