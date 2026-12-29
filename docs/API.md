# Video Console 本機 API 說明

給程式與 AI 助理（例如 Claude Code）直接操作 Video Console（以下簡稱 VC）用。網頁介面做得到的事，幾乎都能透過這組 API 完成：建專案、匯入影片、分割與修剪、語音轉字幕、改字幕、標色、匯出。

配套檔案：

- `tools/vc_client.py`：Python 用戶端（只用標準庫），本文的範例都用它。
- `docs/CLAUDE_SETUP.md`：新電腦交給 Claude 設置的步驟。
- `claude/skills/interview-video-edit/`：用這組 API 剪訪談影片的 Claude SKILL。

## 1. 連線

| 項目 | 說明 |
|---|---|
| 位址 | 只聽 `127.0.0.1`，連接埠 8790；被占用時往後找到 8799 |
| 目前連接埠 | `data/run/server.json` 的 `port` 欄位（VC 執行中才有） |
| 健康檢查 | `GET /api/ping` → `{"ok": true, "instance": "...", "version": "1.8.3", "build": "1.8.3+...", "running": 0, "tray": false}`（`build` 是執行中的程式碼版本，`running` 是執行中的工作數，`tray` 表示有沒有顯示托盤圖示） |
| 必要標頭 | POST、PUT、DELETE 一律加 `X-VC: 1`，否則 403 |
| AI 標頭 | AI 或外部工具加 `X-VC-Actor: ai`（vc_client 預設帶上）：它的修改另存一條復原紀錄，`/undo`、`/redo` 帶同一個標頭只動 AI 自己的步驟；使用者在剪輯頁的 Ctrl+Z 不會復原到 AI 的修改。SSE `project` 事件的 `origin` 為 `ai` |
| 主機檢查 | `Host` 必須是 `127.0.0.1:<port>` 或 `localhost:<port>`，跨站請求一律 403 |
| 資料格式 | JSON 本文，UTF-8；上傳檔案用原始位元組本文（不是 multipart） |
| 錯誤格式 | `{"error": "中文訊息", "status": 409}`，HTTP 狀態碼同 `status` |

### 1.1 啟動方式

```bash
pythonw app/main.py --no-window        # 不開視窗，只跑伺服器
python app/main.py --stop              # 關閉正在執行的 VC
```

其他參數：`--port <n>` 指定起始連接埠、`--data <資料夾>` 指定本機資料資料夾（也可用環境變數 `VC_DATA_DIR`）、`--verbose` 詳細日誌。日誌在 `data/logs/app.log`。專案放在外接硬碟時不用這個參數，用 1.4 節的切換。

打包版（`Video Console.exe`）一樣接受這些參數。

### 1.2 自動關閉與保活

用 `--no-window` 啟動的 VC 沒有托盤圖示，沒有任何視窗連著、也沒有工作在跑時，120 秒後自動關閉。程式操作時要保持一條 `GET /api/events`（SSE）連線，VC 會把它當成開著的視窗。`tools/vc_client.py` 會在背景自動做這件事，斷線也會重連。

從桌面開啟的 VC 會顯示系統托盤圖示，關閉視窗後留在托盤，不會自動關閉，要從托盤右鍵選單或 `POST /api/shutdown` 結束。使用者之後從桌面開啟背景那一份時，啟動程式會呼叫 `POST /api/tray` 補上托盤圖示。

啟動時若發現執行中的那一份跑的是更新前的程式碼（`/api/ping` 的 `build` 不同），啟動程式會先關掉它再重新啟動。它還有工作在執行時，從桌面開啟會先詢問，`--no-window` 啟動則保留它不重啟。

`tools/vc_client.py` 的 `VC()` 也會比對：用 VC 資料夾裡的原始碼算出 `build`（執行檔版讀打包時存下的 `_internal/vc/BUILD`），和執行中那一份不同時，用 `--no-window` 再啟動一次讓啟動程式換掉它，舊的那一份有托盤圖示時換好後補上。被保留時（有工作在執行）在 stderr 印出提示並沿用舊的那一份。這一版之前打包的執行檔沒有 `BUILD`，無法比對，不檢查。

### 1.3 id 規則

所有 id 必須符合 `^[a-z]{1,3}_[a-z0-9]{6,24}$`。VC 自己用的前綴：專案 `p_`、鏡頭 `s_`、版本 `t_`、字幕 `c_`、聲音 `a_`、工作 `j_`。用 `shot.add`、`caption.add` 新增項目時由呼叫端產生 id，例如 `"s_" + 10 碼小寫英數`。

### 1.4 切換資料位置

專案可以改從另一個資料夾讀取（例如外接硬碟）。文件裡寫 `data/` 的地方分成兩類：

| 類別 | 內容 | 切換後 |
|---|---|---|
| 本機（`home`） | `settings.json`、`secrets.json`、`logs/`、`run/`、`tools/`、`workflows/`、`data-location.json`（記住選擇） | 不變，留在這台電腦 |
| 資料位置（`current`） | `projects/`、`trash/`、`tmp/`、`exports/`、`jobs.json`、`costs.json`、`style-library.json`，以及 `library.json`（識別碼）、只存專案資料夾分類與上次開啟專案的 `settings.json` | 換成新位置的 |

`GET /api/system/data-location` 回 `{"home", "current", "external", "missing", "recent"}`：

- `current` 是現在讀取的資料夾，要讀專案檔案時用它，不要寫死 `data/projects`；`external` 為 false 表示就是本機的。
- `missing`：選過的位置這次不能用，已改用本機的；平常是 null。內容是 `{"path", "reason", "back"}`，`reason` 是 `missing`（找不到，硬碟沒接）、`busy`（另一個 VC 正在用）或 `unusable`（唯讀或損壞）；`back` 為 true 表示硬碟又接上了，要再切換一次才會使用。
- `recent`：用過的位置 `[{"path", "current"}]`。

| 端點 | 本文 | 說明 |
|---|---|---|
| `POST .../data-location/check` | `{"path"}` | 只查看，不改任何東西。回 `{"path", "kind", "projects", "free", "limited"}`：`kind` 是 `home`、`existing`（已有的資料資料夾）或 `new`（會在 `path` 建立新的）；`limited` 為 true 表示 FAT32，單檔不能超過 4 GB。選到的資料夾已有別的檔案（例如磁碟根目錄）時，`path` 會是裡面的 `Video Console data` |
| `POST .../data-location` | `{"path", "force"}` | 切換，`path` 空字串是切回本機。回 `{"restarting", "path"}`，`restarting` 為 true 時 VC 會重新啟動（連接埠通常不變，以 `run/server.json` 為準，`/api/ping` 的 `instance` 會變）。有工作在執行或排隊時回 409，`force: true` 才會中斷它們；被另一個 VC 使用回 409；用過的位置現在找不到回 404，不會建立空的 |
| `POST .../data-location/forget` | `{"path"}` | 從 `recent` 移除，不刪檔案；使用中的回 409 |

- 用過的位置靠 `library.json` 的識別碼辨認，磁碟代號改變（E 變 F）也找得到，前提是代號後面的路徑相同。
- 執行中硬碟被拔除時，VC 約幾秒內重新啟動並改用本機的位置；接回來不會自動切換。
- 用戶端：`vc.data_location()`、`vc.switch_data(路徑)`（空字串切回本機，等重新啟動完成才回傳）、`vc.project_dir(pid)`（依目前的位置）。

## 2. 專案資料結構

`GET /api/projects/{pid}` 回 `{"project": {...}}`，重點欄位：

| 欄位 | 內容 |
|---|---|
| `id`、`name`、`rev` | `rev` 每次修改加 1 |
| `settings` | `width`、`height`（自動對齊 8 的倍數）、`fps`（1~60，整數或 29.97；29.97 輸出成 30000/1001）、`aspect`、`fadeIn`、`fadeOut`、`captionStyle`（專案預設字幕樣式的 id，指向 `captionStyles` 裡的一個樣式；新專案預設帶一個「常用：白字細黑框」樣式並設為預設，樣式庫開了自動加入且有樣式時改帶樣式庫）、`exportFolder`（這個專案的輸出資料夾，完整路徑，最多 500 字，前後引號自動去掉，相對路徑或含控制字元回 400；`""` 或沒有時用共用匯出資料夾 `export.folder`；只檢查格式，資料夾到輸出時才建立；APP 改這個欄位時送 `undoable: false`，不列入復原步驟；匯入專案時資料夾在這台電腦不存在就丟掉）、`materialFolder`（素材夾：這支影片的腳本、工具、算圖結果放在哪個資料夾，格式規則和 `exportFolder` 相同，另外不能是整顆磁碟；用 7.1 節的端點設定會順便建立資料夾） |
| `shots` | 鏡頭陣列，順序就是時間軸順序 |
| `takes` | `{take_id: 版本}`，每支匯入或生成的影片、圖片都是一個版本。影片版本與素材可能有 `preview2`、`preview4`：1/2、1/4 解析度預覽檔的路徑（`media/thumbs/<id>_p2.mp4`），由 `preview-files` 產生，只供預覽播放，輸出一律用原檔。有聲音的版本與素材另有 `previewAudio`：預覽播放聲音用的 16 位元立體聲 48 kHz WAV（`media/thumbs/<id>_a.wav`），由 `audio-files` 產生。以 1 以外速度播放的聲音另有 `previewAudioSpeeds`：`{速度鍵: 路徑}`，速度鍵是四捨五入到小數 4 位、去掉尾端 0 的速度（`0.5`、`1.3333`），檔案（`media/thumbs/<id>_a_<速度鍵>.wav`）用輸出同一組 atempo 變速、音高不變 |
| `captions` | 字幕陣列 `{id, start, end, text, say, position, speaker, style, x, y, shot, title, track, pair, disabled, kt}`，時間是序列上的秒數。`say`（最多 500 字，`null` 或空字串時沒有）是配音念法：生成配音時念這段文字，畫面上的字幕不變（例如字幕寫 `Claude`、念法寫 `克勞德`）。`kt` 是 KTV 刷字關鍵幀（6.3 節）：去掉頭尾空白後每個字開始變色的時間，加上最後一個字唱完的時間（比字數多 1 個），都是相對字幕開始的秒數，不會比前一個早；字幕樣式開了 `highlight` 且個數對得上字數時，預覽與輸出把唱到的部分刷成 `highlightColor`（外框 `highlightOutline`）。用 `caption.update` 改文字時，留下的字保留原本的關鍵幀，換掉的字平分被換掉那段的時間；只改 `start`（修剪開頭）時關鍵幀留在時間軸上的原位；整句移動時一起移動。`track` 是所在的字幕軌（`captionTracks` 的 id；沒有或指向已不存在的軌道時算在主字幕軌）。`pair` 是這句所翻譯那句字幕的 id（雙語匯入時英文指向中文），語音對齊時兩句一起移動。`disabled: true` 時保留位置，但不顯示、不輸出、不寫進 SRT。`title: true` 是標題字卡（GR-10）：照樣燒進輸出，但不寫進 SRT。`shot` 是對應的鏡頭，同一鏡頭可以對應多句。設了 `x`、`y`（拖曳過）的字幕在同時出現又互相蓋到時，輸出與預覽會依開始時間把後出現的往畫面中央方向移開 |
| `captionStyles` | 字幕樣式陣列（最多 50 個），用 `captionStyle.add`／`captionStyle.update`／`captionStyle.delete` 修改，欄位與預設值見 `app/vc/opfields.py` 的 `CAPTION_STYLE_FIELDS`。動態欄位（CP-21）：`motion` 是字幕進出場方式，`none`（直接出現，預設）、`fade`（淡入淡出）、`rise`（淡入時從下方半個字高的位置往上浮到定位，退場淡出）、`type`（逐字浮現：每個字花 0.3 秒依序淡入，整句在 `motionIn` 內出齊，退場整句淡出）；`motionIn`、`motionOut` 是進場、退場秒數（0~3，預設 0.4、0.3），兩者加起來超過字幕長度時依比例縮短。預覽與輸出相同（輸出用 ASS 的 `\fad`、`\move`、`\t`）。開了 `highlight`（逐字高亮／KTV 刷字）時 `type` 改用 `fade`。`rise` 會把沒拖曳過的字幕固定在它那一列原本的位置，同一列同時出現的其他字幕不再自動錯開 |
| `captionTracks` | 主字幕軌以外的字幕軌 `{id, name, hidden}`。陣列順序是時間軸上由上到下的順序，主字幕軌永遠在最上面。同時出現在畫面下方的字幕，越下面的軌道越靠近畫面底邊（雙語匯入的英文軌在中文軌下面，所以英文在最下一行、中文在上一行）；畫面上方與中間的字幕相反，越上面的軌道越靠近邊緣。`hidden: true` 的軌道預覽與輸出都不顯示；主字幕軌的開關是 `tracks.captionsHidden` |
| `cast` | 人物陣列 `{id, name, voice, speed, volume, engine, style, model, temperature, pause, comma, pitch, treble, loudness, look, lookRef}`。`temperature`（語氣變化 0.1~1.5）、`pause`（句間停頓 0~3 秒）、`comma`（逗號停頓 0~1.5 秒）、`pitch`（音高 −6~6 半音）、`treble`（高頻 −12~12 dB）、`loudness`（響度 −40~−5 LUFS）是 Audio8Voice 的朗讀參數，`null` 時用 Audio8Voice 預設；`pause` 有值時逐句念再接上指定長度的停頓，`comma` 有值時句子裡每個逗號、頓號、冒號處的停頓拉長到至少這麼久（只拉長、不縮短，也是逐句念），`pitch` 是保留共振峰的移調（長度不變，Audio8Voice 的 ffmpeg 要有 rubberband 濾鏡），`treble` 是 4 kHz 以上的高架濾波增益，`loudness` 有值時把整段配音調到這個響度。`look`（最多 1000 字）是外觀描述：生圖、生影片時，鏡頭描述寫到這個名字（`name` 出現在描述中），就在描述後面加一行「名字：外觀」；鏡頭自己的生圖提示詞照原樣送出。`lookRef` 是外觀參考圖的版本或素材 id，只在介面上供一鍵套用成鏡頭參考圖，被刪除時清成 `null`（可復原） |
| `audio` | 音樂、音效、配音。`track` 是所在音軌的代號：同代號的片段排在同一條音軌，沒有 `track` 的片段自成一條；`track` 為 `voice` 或帶 `captionId` 的片段在配音軌。`track` 為 `mc_camsound` 的是多機位切換的機位聲音（時間軸顯示「機位聲音」，3.7.3 節）。介面拖曳與上傳會避開同軌重疊，`audio.update` 直接改 `track` 不檢查。`color` 是時間軸上的標籤顏色（十六進位色碼，例如 `#4fd18b`，`null` 為預設藍色），只是標記、不影響輸出；`fixed: true` 時連動不移動它；`speed`（0.25~4）只出現在變速鏡頭分離出的原聲，時間軸長度是 `(out - in) / speed`。`denoise` 是降噪 `{on, strength, low, mid, high, sample}`：數值 0~1（預設 0.6、1、1、1），`sample` 是原始檔裡只有雜音的一段 `{from, to}`（秒，至少 0.25 秒，超過 10 秒只取前 10 秒），`null` 時還沒取樣、不降噪。`dereverb` 是去回音 `{on, strength, release, dryness, bass, body, tone}`：`body`、`tone` 是 -1~1，其餘 0~1（預設強度 0.6、release 0.3、dryness 0.5，其餘 0）。`channel` 是只播原始檔的哪一個聲道 `{stream, index}`（第幾條音訊串流、其中第幾個聲道，0~63），或 `{stream, mono: true}` 把該串流的所有聲道平均成單聲道（左右一樣大），`null` 時播第一條音訊串流混成的立體聲。`output` 是輸出聲道（放到混音的哪一邊）：`left`、`right` 把片段混成單聲道（(L+R)/2）後只放左或右聲道，另一邊沒有這段聲音；`mono` 混成單聲道後左右放一樣的聲音；`null`（或傳 `"stereo"`）照原本的左右聲道。它跟 `channel` 不同：`channel` 選原始檔播哪個聲道，`output` 決定播到輸出的哪一邊，兩者可以同時用。KTV 影片可把原唱片段設 `left`、伴奏片段設 `right`，音效與旁白設 `mono`。`on: false` 保留設定但不處理；有取樣的降噪、去回音或指定聲道時，預覽與輸出播 `media/clean/` 裡處理好的檔（`voice-clean`）。`comp` 是壓縮器 `{on, circuit, threshold, ratio, knee, attack, release, autoRelease, makeup, autoGain, rms, link, lookahead, limiter, limiterThreshold, distortion, mix, inGain, outGain}`：缺的欄位用預設值（開啟、circuit 0、threshold −20、ratio 2、knee 0.5、attack 15、release 100、其餘關閉或 0、mix 1），數值夾在範圍內（threshold −60~0 dB、ratio 1~30、knee 0~1、attack 0~200 ms、release 5~5000 ms、makeup、inGain、outGain −30~30 dB、limiterThreshold −20~0 dB、mix 0~1），`circuit` 0~6（Platinum Digital、Studio VCA、Studio FET、Classic VCA、Vintage VCA、Vintage FET、Vintage Opto），`autoGain` 0 關、1 為 0 dB、2 為 −12 dB，`link` 是 `max` 或 `sum`，`distortion` 是 `off`、`soft`、`hard`、`clip`，其他值改回預設，型別不對或有未知欄位時回 400；`rms` 只在 circuit 0 生效。`on: true` 時輸出先把片段範圍（照 `speed`，有處理檔時用處理檔）經壓縮器算成 `media/dyn/<id>-<hash>.wav`（32 位元浮點，設定、來源檔與演算法版本沒變就沿用），再套音量、淡入淡出與避讓；預覽用同一套演算法即時處理 |
| `overlays`、`layers` | 上層畫面與軌道。軌道的 `cam`（最多 20 字）標明這條是哪台攝影機的機位軌，多機位切換畫面時放在這條（3.7.3 節）。上層畫面的 `x`、`y`（-4~4）是左上角佔畫面寬、高的比例，`w`（0.05~4）是寬度佔畫面寬的比例，高度照素材比例；超出畫面的部分被裁掉（填滿就是 `w` 大於 1）。`chroma` 是去背設定 `{on, color, similarity, blend}`：`color` 是 `#rrggbb`，`similarity` 0.01~1、`blend` 0~1（預設 `#00ff00`、0.15、0.1），`on: false` 時保留設定但不去背。影片的 `speed`（0.25~4，沒有時是 1）是每秒時間軸播幾秒素材：`length` 仍是時間軸秒數，用到素材的 `in` 到 `in + length * speed`，聲音用 atempo 同速播放；改速度要保留同一段畫面時，`length` 同時改成 `length * 舊速度 / 新速度`。圖片的 `speed` 不生效。`crop` 是裁剪 `{l, r, t, b}`：從片段自己的畫面左、右、上、下切掉的比例（0~0.98，`l + r` 與 `t + b` 最多 0.98，超過時縮小 `r`、`b`），切掉的部分透明、透出下層；`x`、`y`、`w` 仍是裁剪前整張的位置與大小，所以留下的部分停在原位；四邊都是 0 時存成 `null`，不能加關鍵幀。`rotation`（-3600~3600，預設 0）是逆時針旋轉的角度，方向同鏡頭的 `transform.rotation`，繞裁剪後那塊的中心轉，可加關鍵幀。旋轉或裁剪過、有旋轉關鍵幀的片段不算蓋滿畫面；定格帶著 `t` 當下的 `rotation` 與 `crop`，分割後兩段都保留。`full`（布林，預設 false）是滿版開關：為 true 時預覽與輸出都把整張素材置中放滿畫框（同 `fit_frame`），忽略 `x`、`y`、`w`、`crop`、`rotation` 與這些欄位的關鍵幀，但欄位照存，改回 false 就恢復；`opacity`、`volume`、`chroma` 照常生效。`fullFit`（0.5~1，預設 1）是滿版縮小比例：小於 1 時整張素材縮成這個比例，貼齊畫面上緣、左右置中，下方留給字幕；`fullBg`（`#rrggbb` 或 `null`）是縮小後周圍空位的底色，`null` 時透出下層畫面；有 `fullBg` 的縮小片段算蓋滿畫面。`grade`（格式同鏡頭的 `grade`，含 `grade.wb`；沒有或中性時不調色）是這個片段自己的調色：預覽與輸出都只套在它自己的影片或圖片上，在縮放、裁剪、去背之前（輸出時轉成一個 3D LUT，接在色彩空間轉換之後），不影響其他軌道、字卡與 Logo，示波器量得到；`overlay.update` 可以只給 `grade` 修改，分割後兩段都保留，移回畫面軌時變成鏡頭的 `grade`，鏡頭拉上上層時也帶著自己的 `grade` |
| `adjustments` | 調整圖層陣列 `{id, name, start, length, hidden, grade, opacity, keyframes}`，時間是序列上的秒數；`opacity`（0~1，預設 1）是底下畫面留下多少，0 全黑，用來淡入淡出；格式見下方 |
| `tracks` | 軌道開關，例如 `adjustHidden: true` 隱藏整條調整圖層軌（預覽與輸出都不套用）；`musicOrder` 是音樂軌由上到下的代號（片段的 `track`，沒有 `track` 的用片段 id），沒列到的排在後面，只影響顯示；`audioNames` 是使用者替音軌取的名稱，鍵為音軌代號（音樂軌同 `musicOrder`，另有 `voice` 配音軌、`source` 原聲列），值最多 40 字，連續空白併成一個，沒列到的音軌顯示預設名稱（音訊 1、配音、原聲、機位聲音） |
| `markers` | 時間軸標記陣列 `{id, start, color, name, note?, revision?}`，`start` 是序列秒數；color 可用 `blue`、`red`、`orange`、`yellow`、`green`、`purple`；`note` 是標記內容（最多 2000 字，滑過標記時顯示）；`revision` 是修改意見留下的標記 `"<rid>/<cid>"`（最多 60 字），這種標記不算 YouTube 章節 |
| `review` | 整體的客戶意見，格式同鏡頭的 `review`；客戶寫的整體意見與已刪除鏡頭的意見放在這裡，用 `project.update` 的 `patch.review` 整組取代 |
| `folder` | 首頁的專案資料夾代號（設定 `ui.projectFolders` 的 `{id, name}` 之一，最多 40 字），`""` 是不放資料夾；代號不在設定裡（資料夾已刪除）時顯示在最上層。用 `project.update` 的 `patch.folder` 修改 |
| `flashIgnored` | 輸出前檢查略過的閃幀（`export-check` 的 `flashes[].key`，最多 500 個，超過時留最新的）。用 `project.update` 的 `patch.flashIgnored` 整組取代，可復原 |
| `media` | 素材庫。`tags` 是標籤陣列（每個最多 30 字、每個素材最多 20 個，重複的只留一個），用 `media.update` 的 `patch.tags` 整組取代。p5 動畫輸出的影片可以有 `p5`：`{"page", "segment", "edits": [{"file", "at", "old", "new"}]}`（4.1 節）。`sync` 是多機位對齊 `{cam, t0, rate, loud?}`：這個檔的第 s 秒發生在時鐘的 `t0 + rate * s` 秒（`cam` 是攝影機代號，最多 20 字、不能空白，例如 A、B、C、DJI_D；`t0` 在 ±10000000 內；`rate` 0.9~1.1，修正兩台時鐘的漂移；`loud` −120~0 dB 是人聲段的響度估計，`mcAudio` 用來補音量），`null` 清除；由 `mcsync` 工作、`mcSyncFromOverlay`、`mcNudge` 寫入（3.7.3 節），防抖版本沿用原始檔的 `sync`（加上它的起點）。格式不對時回 400「機位對齊資料格式不正確」 |

鏡頭常用欄位：

| 欄位 | 說明 |
|---|---|
| `name` | 鏡頭名稱 |
| `activeVideo` / `activeImage` | 使用中的版本 id |
| `trimIn` / `trimOut` | 入點／出點，原始影片的秒數；`trimOut: null` 代表播到結尾 |
| `inSequence` | `false` 時預覽與匯出都跳過 |
| `transition` | `{"type": "cut", "duration": 0.5}`；type 可用 `cut`、`crossfade`、`fade_black`、`fade_white`、`wipe_left`、`slide_left`，長度 0.1~5 秒 |
| `color` | 標籤顏色，時間軸片段整段染色；見下表 |
| `notes` | 備註（4000 字內），滑鼠停在片段上會顯示 |
| `review` | 客戶審稿意見陣列 `{by, at, text}`（SB-13）：留言者（60 字內）、留言時間（ISO 字串）、意見（2000 字內）；最多 200 則，沒有文字的略過。由 `POST /review` 加入，用 `shot.update` 的 `patch.review` 整組取代 |
| `duration` | 只有圖片或空白鏡頭時使用的長度 |
| `speed` | 影片播放速度 0.25~4（預設 1），聲音一起變速；時間軸上的長度是 `(trimOut - trimIn) / speed` |
| `smoothSlow` | `true` 時（ED-32），`speed` 低於 1 的影片鏡頭輸出時用動態補幀（ffmpeg `minterpolate`，mci）做出中間畫面，不重複同一格；預覽不套用，輸出較慢，快速晃動或交錯的物體可能有殘影。速度 1 以上、圖片、停用或 `pictureHidden` 的鏡頭不作用 |
| `disabled` | `true` 時保留位置，預覽與輸出都是黑畫面加靜音 |
| `pictureHidden` | `true` 時畫面在預覽與輸出都是黑色（空白鏡頭也不顯示文字卡），原聲照常播放與輸出，不分離、不移動；給整段被滿版上層片段蓋住的鏡頭，或不露臉的講者用（之後改回 `false` 就露臉，聲音一直在原位） |
| `pictureAuto` | 誰決定 `pictureHidden`：`true` 是伺服器因為上層片段從頭到尾蓋滿而自動隱藏；`false` 是使用者自己切換過；沒有這個欄位表示沒人決定過。每次修改專案後（`/ops`、`/edit` 與其他會改專案的 API），伺服器在同一個復原步驟裡同步：蓋滿（不算停用、隱藏軌、半透明、去背、關鍵幀、旋轉裁剪、PNG 的片段，頭尾容許半格）、畫面還顯示且沒有 `pictureAuto` 的鏡頭設 `pictureHidden: true, pictureAuto: true`；不再蓋滿時 `pictureAuto: true` 的鏡頭改回顯示並移除欄位；這次修改切換了 `pictureHidden` 的鏡頭設 `pictureAuto: false`，之後不自動改，但手動顯示的鏡頭不再被蓋滿時移除欄位、恢復自動。復原、重做、還原快照不同步 |
| `audioDetached` | `true` 時鏡頭本身無聲，原聲改由音訊軌上 `shotId` 指向它的片段播放（見 3.7 的 `detach`） |
| `volume` | 鏡頭原聲音量 0~4（預設 1，原音量），整段同一個值；`audioDetached` 時不作用，`detach` 時帶到分離出的音訊片段 |
| `comp` | 鏡頭原聲的壓縮器，格式與輸出方式同音訊片段的 `comp`；`audioDetached` 時不作用，`detach` 時帶到分離出的音訊片段 |
| `parked` | 鏡頭移出序列時收起的項目 `{"captions", "audio", "overlays", "adjustments"}`，時間從鏡頭開頭算；放回序列時由連動放回（見 3.2） |
| `grade` | 只套在這個鏡頭畫面的調色，格式同下方調整圖層的 `grade`，調整圖層再疊在上面；只對影片、圖片鏡頭有效 |
| `masks` | 遮罩框，最多 8 個：`{x, y, w, h, mode, strength}`。`x`、`y`、`w`、`h` 是佔畫面寬、高的比例（`w`、`h` 0.02~1，框被夾在畫面內），`mode` 是 `blur`、`mosaic`、`image`、`text` 或 `erase`。`blur`、`mosaic` 的 `strength` 0.1~1 控制模糊程度或格子大小；`image`、`text` 的 `strength` 是不透明度。`image` 另有 `media`（媒體庫圖片 id，等比例縮進框裡置中，找不到時不顯示）；`text` 另有 `text`（最多 200 字，可換行）、`font`（字型名稱，空字串用微軟正黑體）、`color`（`#rrggbb`，預設白色），字自動縮放到框裡放得下的最大。圖片與文字先畫成框大小的透明 PNG（`media/cache/sticker-*.png`），預覽與輸出疊同一張。`erase` 是擦除框（只用在影片鏡頭，`strength` 不影響）：不即時畫，由剪輯指令 `erase`（3.7 節）把框裡的東西逐格擦掉、補上周圍畫面，做成擦除版本；鏡頭播放的擦除版本是用目前這些擦除框、目前的輸出尺寸與縮放方式做的（已擦除）時，預覽與輸出略過這些框，否則預覽畫虛線框標「待擦除」，輸出不處理。選填 `track`：追蹤路徑 `[[素材秒數, dx, dy], ...]`（3.8.1 節），時間由小到大、最多 4000 點，`dx`、`dy` 是相對框本身 `x`、`y` 的位移（畫面比例 -1~1），點與點之間直線移動、頭尾之外停在端點；空陣列或省略就是固定框。不蓋上層畫面與字幕 |
| `transform` | 鏡頭畫面的不透明度、位置、縮放、旋轉、裁剪與變形（ED-30）：`{opacity, x, y, rotation, scale, scaleX, scaleY, anchorX, anchorY, crop: {l, r, t, b}, distort: {tl, tr, br, bl}}`，缺的欄位用預設值。`opacity` 0~1；`x`、`y`、`anchorX`、`anchorY` 是佔畫面寬、高的比例（-4~4，原點在畫面中央，Y 往上為正）；`rotation` 度（-3600~3600，逆時針為正）；`scale`、`scaleX`、`scaleY` 0.01~10，實際寬、高比例是 `scale × scaleX`、`scale × scaleY`；`crop` 各邊 0~0.98（左加右、上加下合計不超過 0.98），修掉的邊變黑色；`distort` 每個角 `[x, y]`（-4~4，佔畫面比例，Y 往上）。套用順序：遮罩、修剪、變形、繞錨點縮放與旋轉、移動。不改變畫面時存成 `null`。只對影片、圖片鏡頭有效 |
| `keyframes` | 鏡頭畫面不透明度的關鍵幀 `[{t, opacity}]`（`t` 是鏡頭片段內的時間軸秒數），有時取代 `transform.opacity`，做淡入、淡出；格式與行為見下方關鍵幀說明，`null` 或空陣列時沒有 |
| `chroma`、`backdrop` | 主軌鏡頭的綠幕去背，格式同上層畫面的 `chroma`（`{on, color, similarity, blend}`）。開啟時在放進畫框、遮罩之後去背（`contain` 的邊條補成去背顏色），再套 `transform`（透明處維持透明，`opacity` 改透明度），最後疊在 `backdrop` 上。`backdrop` 是媒體庫圖片的 id，以 `cover` 方式填滿畫面且不跟著 `transform` 移動；`null` 或找不到時是黑底。沒開去背時，`backdrop` 只在 `transform` 有作用（裁剪、縮小、移動、旋轉、變形、透明度）時生效：鏡頭畫面照 `transform` 放好，空出來的地方露出 `backdrop`，不是黑色（例如舊影片只裁出講師方框，旁邊換成新投影片）；沒有 `transform` 時畫面蓋滿，看不到 `backdrop`。只對影片、圖片鏡頭有效 |

停用片段在各軌用的欄位：鏡頭、字幕、上方畫面是 `disabled`，音訊是 `muted`，調整圖層是 `hidden`。

標籤顏色（介面上的 7 個選項）：

| 值 | 介面名稱 |
|---|---|
| `null` | 無顏色 |
| `#ff6b6b` | 紅色 |
| `#f5b14c` | 橘色 |
| `#c6f24e` | 萊姆綠 |
| `#4fd18b` | 綠色 |
| `#6ea8ff` | 藍色 |
| `#b28cff` | 紫色 |

調整圖層的 `grade`（缺的欄位用中性值補上，超出範圍會被夾住）：

| 欄位 | 範圍 | 中性值 | 說明 |
|---|---|---|---|
| `global`、`shadows`、`midtones`、`highlights` | 物件 | | 四個色輪，各有下面五個欄位 |
| 　`r`、`g`、`b` | -1~1 | 0 | 色輪色點的顏色偏移 |
| 　`sat` | 0~2 | 1 | 飽和度 |
| 　`bright` | -1~1 | 0 | 亮度 |
| `temp` | 2500~10000 | 5000 | 色溫，越高越暖 |
| `tint` | -100~100 | 0 | 色調，正值偏洋紅、負值偏綠 |
| `hue` | -180~180 | 0 | 色相旋轉（度） |
| `mix` | 0~1 | 1 | 混合比例 |
| `wb` | 物件 | | 白平衡區塊，在色輪之前套用，欄位見下表 |

`grade.wb` 白平衡（取樣一塊應該是灰色的地方，算出讓它變灰的三色增益，再加色溫、色調、色調曲線）。每個欄位都是數字，調整圖層的關鍵幀可以漸變：

| 欄位 | 範圍 | 中性值 | 說明 |
|---|---|---|---|
| `r`、`g`、`b` | 0.01~1 | 0.5 | 取樣到的顏色（應該是灰色的那塊）；三個相等時不校正 |
| `x`、`y`、`size` | 0~1、0~1、0.01~1 | 0.5、0.5、0.1 | 取樣位置（畫面比例）與方框邊長（畫面寬的比例），只記錄、不影響畫面 |
| `amount` | 0~1 | 1 | 校正強度：1 把取樣色完全變灰 |
| `exposure`、`level` | 0~1、0.05~0.95 | 0、0.5 | 曝光：把取樣處亮度拉到 `level`，`exposure` 是拉多少 |
| `temp`、`tint` | -100~100 | 0 | 色溫（正值暖）、色調（正值偏洋紅） |
| `hue` | -180~180 | 0 | 色相旋轉（度） |
| `sat` | -1~1 | 0 | 飽和度增減 |
| `blacks` | -1~1 | 0 | 黑位：正值把最暗處壓到黑 |
| `lift`、`gain`、`gamma` | -1~1 | 0 | 暗部提升、亮部增益、中間調 |
| `fill` | -1~1 | 0 | 補光：提亮暗部與中間調，亮部幾乎不動 |
| `bright`、`contrast` | -1~1 | 0 | 亮度、對比 |
| `shadows`、`midtones`、`highlights` | 0~1 | 1 | 這個區塊對暗部、中間調、亮部的作用比例 |
| `mix` | 0~1 | 1 | 白平衡區塊整體的混合比例 |

增益限制在 0.25~4 倍。`/analyze` 與 `/auto-color`（3.8 節）會自動算出這個區塊。

關鍵幀 `keyframes`：`[{"t": 0, "opacity": 0}, {"t": 2.5, "opacity": 1}]`，`t` 是片段內的秒數（取到 0.001 秒），最多 200 個，同一個 `t` 以後給的為準。兩個關鍵幀之間平順變化，第一個之前、最後一個之後維持端點的值。某個欄位只要有關鍵幀，就以關鍵幀為準，片段本身的那個欄位不再使用；沒有關鍵幀的欄位照舊。

| 片段 | 可加關鍵幀的欄位 |
|---|---|
| 音訊 `audio` | `volume`（0~4，1 是原音量） |
| 上方畫面 `overlays` | `x`、`y`、`w`、`opacity`、`rotation`、`volume`（圖片沒有 `volume`；`crop` 不能加） |
| 調整圖層 `adjustments` | `grade`（整組調色，格式同上表）、`opacity`（0~1，淡入淡出：主畫面與上方畫面軌一起往黑色漸變，字幕只在 `settings.gradeCaptions` 開啟時跟著變） |
| 鏡頭 `shots` | `opacity`（畫面不透明度 0~1，`t` 是鏡頭片段內的時間軸秒數；淡入、淡出用） |

鏡頭的 `keyframes` 只記畫面的 `opacity`：有關鍵幀時取代 `transform.opacity`（位置、縮放等其他 transform 欄位照舊），預覽與輸出都在黑底上漸變（有去背時改透明度、透出 `backdrop`）；輸出只在有變化的區段套濾鏡。分割鏡頭時兩段各自保留原位的關鍵幀（切點補一個當下的值），修剪開頭時關鍵幀留在原本的畫面上。鏡頭原聲的音量關鍵幀另存在該版本的 `gainKeys`（見 3.7 `keyframe`）。字幕不能加關鍵幀；鏡頭可以有自己的 `grade`，但要漸變的調色用調整圖層。

鏡頭在序列上的位置：依 `shots` 順序把 `inSequence` 的鏡頭接起來，每段長度是 `trimOut - trimIn`（影片）或 `duration`（圖片），有轉場時與下一段重疊轉場長度。

最後一個鏡頭的 `transition` 不是 `cut` 時當成整部片的收尾（序列片段多一個 `ending: {type, duration}`，長度不超過鏡頭本身）：在鏡頭最後幾秒 `crossfade`、`fade_black` 淡出成黑色，`fade_white` 轉成白色，`wipe_left` 由右往左擦成黑色，`slide_left` 往左滑出、露出黑色；鏡頭原聲同時淡出。只作用在主軌畫面，上方軌、字幕與音訊軌不受影響。

## 3. 修改專案：ops

```
POST /api/projects/{pid}/ops
{"ops": [...], "label": "分割片段", "undoable": true}
→ {"rev": 12, "changed": [...]}
```

- 一次呼叫是一個復原步驟（介面上的 Ctrl+Z 會整批收回）。
- 修改讓鏡頭被上層片段蓋滿或不再蓋滿時，同一步驟裡自動隱藏或顯示該鏡頭的畫面（見 2 節 `pictureAuto`）。
- 修改後沒有任何片段的上層畫面軌（`layers`）與額外字幕軌（`captionTracks`），同一步驟裡自動刪除（送出 `layer.delete`、`captionTrack.delete`，復原時一起回來）。這次修改自己 `layer.add`／`layer.update`／`layer.move`／`captionTrack.add`／`captionTrack.update` 到的軌道保留（新增的空軌等下一次修改才移除）；`undoable: false`、帶 `coalesce` 的修改、`project.replace`、復原與重做不清理。「畫面」「原聲」與第一條「字幕」列不受影響，音訊軌本來就只在有片段時存在。上傳到已被移除的空軌時，伺服器先把那條軌加回最上層。
- 回應不含整個專案，要最新內容請再 `GET /api/projects/{pid}`。
- 一批最多 2000 個 op。
- 其他本文欄位：`undoable: false` 不進復原堆疊；`coalesce`（64 字內字串，短時間內相同字串的連續修改合併成一個復原步驟，例如連續打字）；`batch`（64 字內字串，原樣附在這次修改的 `project` 事件上，供呼叫端辨認自己送出的修改）。

### 3.1 op 一覽

| op | 參數 |
|---|---|
| `shot.add` | `{"shot": {"id": "s_...", ...}, "index": 3}` |
| `shot.update` | `{"id": "s_...", "patch": {...}}` |
| `shot.delete` | `{"id": "s_..."}` |
| `shot.move` | `{"id": "s_...", "index": 0}` |
| `caption.add` | `{"item": {"id": "c_...", "start": 1.2, "end": 3.4, "text": "..."}}` |
| `caption.update` | `{"id": "c_...", "patch": {"text": "...", "start": 1.0}}` |
| `caption.delete` | `{"id": "c_..."}` |
| `audio.*`、`overlay.*`、`cast.*` | 同 caption 的 add／update／delete 格式 |
| `adjust.add` | `{"item": {"id": "adj_...", "start": 0, "length": 6, "grade": {"temp": 6500}}}` |
| `adjust.update` | `{"id": "adj_...", "patch": {"start": 1.5, "grade": {...}}}`；`grade` 整組取代，沒給的欄位回到中性值。淡入淡出：`{"patch": {"keyframes": [{"t": 0, "opacity": 0}, {"t": 1, "opacity": 1}]}}`；移除淡入淡出送 `opacity: 1` 並拿掉 `keyframes` 裡的 `opacity` |
| `adjust.delete` | `{"id": "adj_..."}` |
| `marker.add`、`marker.update`、`marker.delete` | 標記，格式同 caption |
| `item.derive` | `{"id": "m_...", "patch": {"wave": "media/thumbs/m_..._wave100.json", "alphaCodec": "vp9"}}`：重新讀檔得到的版本或素材資料（波形檔、縮圖 `thumb`、膠卷縮圖 `strip`、透明 webm 的編碼 `vp8`／`vp9`、預覽檔 `preview2`／`preview4`），開啟專案時的補齊流程使用，一般修改不需要 |
| `item.relink` | `{"id": "m_...", "patch": {"file": "media/...", "duration": 8.0}, "unset": ["wave"]}`：把素材或版本換成另一個檔（重新連結），用到它的鏡頭與片段不動。由 `upload?target=relink` 的工作送出，一般不直接用 |
| `captionStyle.*`、`take.*`、`media.*`、`layer.*` | 樣式庫、版本、素材、軌道 |
| `layer.move` | `{"id": "l_...", "index": 0}`：調整上層畫面軌的疊放順序，`index` 0 是畫面軌正上方，最後一個蓋在最上面；軌道上的片段、名稱、隱藏、靜音跟著走，超出範圍時夾到頭尾，位置沒變時不算修改 |
| `captionTrack.add` | `{"track": {"id": "ct_...", "name": "English", "hidden": false}, "index": 1}`：新增字幕軌，`index` 不給時加在最下面；名稱 40 字內 |
| `captionTrack.update` | `{"id": "ct_...", "patch": {"name": "...", "hidden": true}}` |
| `captionTrack.delete` | `{"id": "ct_..."}`：連同軌道上的字幕一起刪除，復原時一起回來 |
| `project.update` | `{"patch": {"name", "notes", "settings", "style", "tracks", "review", "folder", "flashIgnored"}}` |
| `batch` | `{"op": "batch", "ops": [...]}`：多個 op 包成一組 |
| `linked` | `{"op": "linked", "ops": [...]}`：鏡頭變動時字幕、配音、上層畫面跟著移動；加 `"shift": false` 只收起、放回，不平移 |

字幕文字上限 2000 字（片尾名單、AI 使用揭露這類長字卡也放得下），超過時整批回 400，不會截斷。`caption.add`、`caption.update` 的 `track` 指向不存在的字幕軌時，整批回 400。

各種 `*.update` 可以多帶 `"unset": ["欄位", ...]` 把欄位整個拿掉（例如 `{"op": "audio.update", "id": "a_...", "patch": {}, "unset": ["keyframes"]}`）；和設成 `null` 不同，拿掉後回到「沒有這個欄位」的預設行為。

### 3.2 連動（linked）

介面上「連動上下軌」開著時，鏡頭的修剪、移動、刪除都用 `linked` 包起來送出。後端會依鏡頭前後的位置變化，把字幕、配音、音樂、上層畫面、調整圖層一起平移（調整圖層只移開始時間，長度不變）；刪除鏡頭時，整句落在該鏡頭範圍內的字幕（與它的配音）一起刪除；跨過刪除範圍的字幕剪掉那一段後往前補（剩不到 0.5 秒也刪除）。整段落在刪除範圍內的音訊、上層畫面、調整圖層一起刪除，跨過刪除範圍的上層畫面、調整圖層、分離的原聲（帶 `takeId`／`shotId`）與配音軌上的錄音（`track: "voice"`，或帶 `captionId` 但媒體 `source` 沒有 `captionId`）剪掉那一段後往前補；後面剪出的片段不帶 `captionId`，綁定的字幕被刪除時第一段的 `captionId` 改成 `null`。由字幕產生的配音（媒體 `source.captionId`）不剪斷，跟著字幕開頭移動。素材庫的音樂與音效（沒有 `takeId`、`shotId`）跨過刪除範圍時不剪斷：整段保留（開頭落在刪除範圍內時移到刪除點），`in`、`out`、淡入淡出不變，只把 `keyframes` 跟著畫面走：刪除或縮短（含修剪鏡頭開頭）時，落在剪掉範圍內的關鍵幀刪掉、後面的往前補，接點補一個沿用剪掉範圍結尾數值的關鍵幀；加長、在中間插入鏡頭或定格時，後面的關鍵幀往後推，新加的那段頭尾各補一個沿用插入點數值的關鍵幀（整段維持同一音量）。聲音整段在變動點之後時只改 `start`，關鍵幀不動；分割不改關鍵幀。同一批 op 裡留下的鏡頭順序有變（`shot.move`）時，關鍵幀一律不動。把鏡頭移出序列（`inSequence: false`）時，整個落在它上面的項目收進鏡頭的 `parked`，放回序列時回到鏡頭的新位置。同一批 op 自己改過的項目（開始時間有變或新加入）與 `fixed` 的音訊不移動。

介面上連動關閉、但有鏡頭收著項目時，鏡頭編輯會用 `{"op": "linked", "shift": false}` 送出，只負責放回。生成工作（`POST /api/jobs` 的 `payload.link`）與匯入劇本（`link`）預設連動，送 `false` 時不移動其他軌。

程式操作時，凡是會改變鏡頭位置或長度的 op（trim、delete、move、add），都建議用 `linked` 包起來，否則字幕會停在原本的時間。

### 3.3 範例：在原始影片第 12.5 秒分割鏡頭

依時間軸位置分割時，直接用 3.7 的 `vc.edit(pid, "split", t=...)` 比較簡單，它還會給後段每個版本一份複本（同一個檔案），兩段可以各自換版本；下面的手動做法兩段共用版本。以下是依原始影片秒數自己組 op 的做法，分割就是「前段改出點」加上「複製一份當後段」：

```python
shot = next(s for s in project["shots"] if s["id"] == sid)
index = project["shots"].index(shot)
tail = {**shot, "id": new_shot_id(), "trimIn": 12.5, "trimOut": shot["trimOut"]}
vc.ops(pid, [{"op": "linked", "ops": [
    {"op": "shot.update", "id": sid, "patch": {"trimOut": 12.5, "transition": {"type": "cut", "duration": 0.5}}},
    {"op": "shot.add", "shot": tail, "index": index + 1},
]}], label="分割片段")
```

### 3.4 範例：標色加備註（不刪）

```python
vc.ops(pid, [{"op": "shot.update", "id": sid,
              "patch": {"color": "#f5b14c", "notes": "停頓 3.2 秒，評估是否刪除"}}], label="標記")
```

### 3.5 範例：刪除鏡頭（字幕跟著刪）

```python
vc.ops(pid, [{"op": "linked", "ops": [{"op": "shot.delete", "id": sid}]}], label="刪除鏡頭")
```

### 3.6 復原與版本紀錄

| 端點 | 說明 |
|---|---|
| `POST /api/projects/{pid}/undo`、`/redo` | 等同 Ctrl+Z／Ctrl+Shift+Z。回應 `{rev, label, at?}`：`at` 是這一步改到的最早時間（秒，序列時間），給「跳到修改位置」用；只改了沒有時間位置的東西（設定、人物表等）時省略 |
| `GET /api/projects/{pid}/history` | 伺服器端快照列表 |
| `POST /api/projects/{pid}/history/{rev}/restore` | 還原到某個快照（可再復原） |

### 3.7 剪輯指令：/timeline 與 /edit

剪輯頁的快捷鍵功能（分割、裁剪、定格、分離原聲、倒放、音量、關鍵幀、修剪模式）本身就是送這些指令，按鍵與 Claude 共用 `vc/edits.py` 這一份實作。指令用時間軸上的秒數指定位置，伺服器算出 op 再送出：鏡頭變動預設用 `linked` 包起來（字幕、音訊、上方畫面跟著移動；`roll`、`slip`、`slide` 例外，只動畫面），一次呼叫是一個復原步驟。

先讀時間軸，知道每個片段在哪裡：

```
GET /api/projects/{pid}/timeline
→ {"duration": 42.5,
   "clips": [{"shotId", "index", "name", "source", "takeId", "start", "length", "in", "out", "speed", "disabled", "pictureHidden", "audioDetached"}],
   "items": [{"type", "id", "start", "length", "name", "keyframes"}],
   "markers": [{"id", "start", "color", "name", "note"?, "revision"?}]}
```

- `clips`：畫面軌依序排列；`start`、`length` 是序列秒數，`in`、`out` 是原始影片秒數，`index` 是在 `shots` 陣列中的位置；`source` 是 `video`、`image` 或 `empty`（空白鏡頭）。
- `items`：其他軌的片段，`type` 是 `overlay`、`audio`、`caption`、`adjust`；`keyframes` 是關鍵幀數量。

再送指令：

```
POST /api/projects/{pid}/edit
{"cmd": "split", "t": 12.5}
→ {"label": "分割鏡頭", "changed": [...], "rev": 13, "id": "s_..."}
```

回應同 3 節。

共用參數：`t` 是序列秒數；`type` 是片段種類 `shot`（預設）、`overlay`、`audio`、`caption`、`adjust`；`id` 是片段 id。沒給 `id` 時取 `t` 下方的片段（鏡頭取畫面軌，其他種類取第一個蓋到 `t` 的片段）。可選 `link: false`（剪輯頁「連動」關閉時送）讓鏡頭變動不帶動其他軌，一起送出的工作也帶 `payload.link: false`；可選 `coalesce`，用法同 3 節的本文欄位，只拿來合併改同一批欄位的連續指令（合併後復原只還原第一次修改前的那些欄位，剪輯頁連按音量鍵時依「整段」或「區域」分開）。

| cmd | 參數 | 作用 | 回傳的 `id` |
|---|---|---|---|
| `split` | `t`，可選 `type`、`id` | 在 `t` 切開片段；關鍵幀分到兩段，切點補一個關鍵幀保持值不變 | 後段 |
| `splitAll` | `t` | 把 `t` 經過的每一軌一起切開 | |
| `closeSlideGap` | `t`，可選 `layer` | 縮短課程影片換投影片的停頓：從 `t` 剪到 `layer`（不給時取 `t` 位置名稱含「投影片」的上層軌，沒有時取最上面有圖片片段的軌）的下一個剪接點，每一軌一起切開、刪掉中間的鏡頭並往前補，上一句字幕留在剪點後的碎片刪掉，每一列字幕在剪點後 1 秒內開頭的下一句拉到剪點；一個復原步驟，不看 `link`。距離超過 10 秒、中間有字幕開頭、上一句在剪接點後還有超過 1 秒時拒絕。回傳 `by`（剪掉的秒數） | |
| `trim` | `t`、`side`（`start` 或 `end`），可選 `type`、`id` | `start` 刪掉 `t` 之前的部分，`end` 刪掉之後的部分；畫面軌後面的鏡頭往前補 | |
| `freeze` | `t`，可選 `type`（`shot` 或 `overlay`）、`id`、`length` | 在 `t` 切開影片鏡頭，中間插靜止畫面（預設 5 秒，`length` 指定秒數，0.2 到 600），並送出 `lastframe` 工作擷取那一格（回傳的 `job`）；`t` 在鏡頭頭尾時定格加在前面或後面。`type` 為 `overlay`（上方影片片段）時專案先不變，只送出 `lastframe` 工作；工作擷取那一格後，圖片加入素材庫、片段在 `t` 切開、後段往後移 5 秒、中間插入定格，算一個復原步驟（固定 5 秒，不接受 `length`）。定格取 `t` 當下的位置、大小、透明度與 `rotation`，`crop` 照舊，不帶關鍵幀 | 定格鏡頭（`overlay` 時沒有） |
| `detach` | `id` 或 `t` | 把鏡頭原聲拆成音訊片段，鏡頭改成無聲 | 新的音訊片段 |
| `restore` | `id`（鏡頭或它的原聲片段） | 刪掉原聲片段，鏡頭恢復有聲 | |
| `reverse` | `id` 或 `t` | 第一次送出 `reverse` 工作產生倒放影片（不改專案，回傳 `job`）；已有倒放版本時在正放、倒放之間切換，修剪範圍跟著鏡像 | |
| `stabilize` | `id` 或 `t`，可選 `type`（`shot` 或 `overlay`）、`on`、`settings` | 換成防抖版本或換回原始影片。`on` 不給時切換，`true` 確保已防抖，`false` 換回原始影片。`settings` 是防抖設定（見 3.7.1）：已用同一組設定做過、範圍又蓋得到的版本直接換上，否則送 `stabilize` 工作從原始影片重做（回傳 `job`，期間播原始影片，做完自動換上）；已用別組設定防抖的片段先換回原始影片再重做。不給 `settings` 時沿用任何現成的防抖版本，沒有才用預設值做。已是這組設定時不變（`changed: false`） | |
| `stabilizeShots` | `ids`（鏡頭 id 陣列），可選 `on`（預設 `true`）、`settings` | 多選鏡頭一次防抖：`on` 為 `true` 時處理還沒防抖的影片鏡頭（給 `settings` 時也處理用別組設定防抖的），已有合適防抖版本的直接換上，沒有的各送一個 `stabilize` 工作（回傳 `jobs` 陣列）；`false` 時把已防抖的換回原始影片。沒有影片的鏡頭略過，換版本的部分是一個復原步驟 | |
| `erase` | `id` 或 `t`，可選 `on` | 只用在影片鏡頭（`type` 不是 `shot` 時回 400）。把鏡頭換成擦除版本（擦除框裡的東西逐格擦掉、補上周圍畫面）或換回原始影片。`on` 不給時切換：已擦除就換回原始影片，否則擦除；`true` 確保用目前的擦除框擦過；`false` 換回原始影片。已有用同一組擦除框、同一個輸出尺寸做過，範圍又蓋得到修剪的版本直接換上；否則送 `erase` 工作（回傳 `job`，範圍是修剪範圍前後各多 0.5 秒，夾在影片長度內，期間播原始影片，做完自動換上）；正在播用別組框做的擦除版本時先換回原始影片再重做。已擦除時 `on: true` 不變。換版本時修剪換算成新版本的秒數，擦除框與其他遮罩的追蹤路徑一起平移，框在畫面上的位置不變。沒有擦除框、`on: false` 但沒有擦除版本時回 400 | |
| `declip` | `id`，可選 `type`（`shot` 預設或 `audio`） | 壓低爆音：`audio` 把壓低量乘進音訊片段的音量關鍵幀；`shot` 依鏡頭音量重算影片版本的 `volumeKeys`（原始檔秒數），已無爆音時清掉舊的。回應多一個 `spans`（爆音段數） | |
| `lift` | `id`，可選 `layer`（畫面軌 id 或 `new`，預設新軌）、`start` | 鏡頭移到上層軌，畫面軌留下空白鏡頭；指定既有軌時放進 `start` 附近夠長的空檔。變速、已分離原聲的鏡頭不行 | 新的上方片段 |
| `drop` | `id`（上方片段）、`index`（0 到鏡頭數） | 上方片段移回畫面軌成為新鏡頭，保留同一段檔案 | 新鏡頭 |
| `rippleDelete` | `type`（`caption`、`audio`、`overlay`、`adjust`）、`id` | 刪掉片段，同一軌後面的片段往前補；字幕與它的旁白一起刪 | |
| `title` | `template`、`values`（`{欄位: 文字}` 或 `{欄位: {text, color, boxColor}}`）、`start`，可選 `len`（1 到 30 秒） | 依標題範本加字卡：每個欄位一條字幕與一個字幕樣式，外觀相同的樣式沿用。範本與欄位見 `GET /api/title-templates` | 第一條字幕 |
| `glossaryFix` | 可選 `ids`（字幕 id 清單，預設全部） | 依設定的字幕用語詞庫改正字幕錯字，一次一個復原步驟 | |
| `place` | `media`（素材 id 或清單），可選 `at`、`layer`（畫面軌 id 或 `new`）、`track`、`soundOnly` | 素材放上時間軸：圖片、影片成為新鏡頭（插在 `at` 所在位置，沒給放最後），給 `layer` 時放上方軌；音訊放在 `at`。`soundOnly: true` 時影片只取聲音，在 `at` 加音訊片段（`track` 指定音軌），不新增鏡頭、不改序列長度；沒有聲音軌的影片略過，全部都沒有時回 400「這些影片沒有聲音軌，沒有加入音軌」 | 第一個新項目 |
| `moveShots` | `ids`、`index` | 鏡頭依原順序整組移到其餘鏡頭的第 `index` 個位置 | |
| `roll` | `id`（剪接點前的鏡頭）、`by` | 把這個鏡頭與下一個鏡頭之間的剪接點移動 `by` 秒（正數往後）：前一個鏡頭的出點、後一個的入點一起改，總長度與其他鏡頭不變；素材或鏡頭長度不夠時移到能移的最遠處，回傳實際的 `by` | 兩個鏡頭有原聲時分離原聲 |
| `slip` | `id`、`by` | 影片鏡頭的入點、出點一起移動 `by` 秒（正數換成較晚的畫面），位置與長度不變 | 有原聲時分離原聲 |
| `slide` | `id`、`by` | 鏡頭內容不變，跟前後兩個剪接點一起移動 `by` 秒：前一個鏡頭變長、後一個變短（或反過來） | 三個鏡頭有原聲時分離原聲 |
| `volume` | `type`、`id`、`db`，可選 `in`、`out`、`t` | 音量加減 `db`（例如 1 或 -1）；給 `in`、`out`（序列秒數）時只調區域內，兩端自動加關鍵幀，前後各 0.1 秒漸變。另回 `level`（調整後的音量：有區域時是區域起點的值；片段有音量關鍵幀時是 `t` 處的值，沒給 `t` 用片段起點）與 `partial`（是否只調了區域內） | |
| `mute` | `type`、`id`（或 `ids`，同一種片段的 id 清單）、`in`、`out` | 把 `in` 到 `out`（序列秒數）靜音：加四個音量關鍵幀，`in`、`out` 兩點是 0，往外 0.03 秒各一點保持原本音量（淡出淡入避免爆音）；區域內原有的音量關鍵幀拿掉，其他欄位保留。`shot` 寫進該版本的 `gainKeys`（影片檔秒數），`audio`、`overlay` 寫進片段的 `keyframes`。給 `ids` 時跳過區域沒蓋到或沒有聲音的片段，全部都不行才回錯誤。另回 `count`（靜音了幾個片段） | |
| `cutRange` | `mode`、`in`、`out`；`mode` 為 `clips` 時另給 `type`、`ids` | 剪掉 `in` 到 `out`（序列秒數），一次復原。`clips`：`ids` 的片段在兩端分割，區域內那段刪除、留空白；`type` 為 `shot` 時改把區域內那段的 `volume` 設成 0（畫面不留空）。`picture`：所有軌道在兩端各做一次 `splitAll`，再刪掉區域內的鏡頭（`link` 開著時其他軌跟著刪除並往前補）。被兩端切開的同一句字幕，剩下的段落首尾相接時合併回一句（`kt` 跨過刪除段的標記移到切點）。一段片段有一半以上在區域內就算在區域內。另回 `count`（刪除或靜音了幾段） | |
| `keyframe` | `type`、`id`、`t`，可選 `values` | 在 `t` 記下片段目前的值當關鍵幀；`values` 例如 `{"opacity": 0}` 覆蓋要記的值。`type` 為 `shot` 時：`values` 有 `opacity` 就記畫面不透明度，寫進鏡頭的 `keyframes`（片段內秒數，不能同時記其他欄位）；否則記鏡頭原聲的音量倍數，寫進該版本的 `gainKeys`（影片檔秒數，乘在鏡頭 `volume` 與壓低爆音的 `volumeKeys` 上） | |

限制（違反時回 400 與中文說明）：

- `volume` 用在 `audio`、上方影片（`overlay`）與鏡頭（`shot`，改鏡頭的 `volume`）。鏡頭原聲只能整段調，`in`、`out` 只蓋到一部分時要先 `detach`；已分離的鏡頭請調分離出的音訊片段；圖片沒有聲音。
- `mute` 用在 `shot`（原聲，要有聲音且未分離）、`audio` 與上方影片（`overlay`）；區域要蓋到片段至少 0.01 秒；圖片、字幕、調整圖層沒有聲音。
- `cutRange` 的 `in` 要比 `out` 早至少 0.01 秒；`clips` 的 `ids` 不可空，區域沒蓋到任何選取片段時回錯誤；`picture` 區域裡沒有鏡頭時回錯誤。
- `keyframe` 只能用在 `audio`、`overlay`、`adjust` 與 `shot`，`values` 只能用 2 節關鍵幀表裡的欄位；`shot` 只能記 `opacity`（畫面）或 `volume`（原聲，鏡頭要有原聲且未分離），`t` 要落在鏡頭片段內。`adjust` 只記 `values` 給的欄位（例如 `{"opacity": 0}` 只加淡入淡出的關鍵幀，不切開調色）；沒給 `values` 時記 `grade`，已有 `opacity` 關鍵幀時連 `opacity` 一起記。
- 變速中的鏡頭 `detach` 後，音訊片段帶 `speed`（來源秒數／時間軸秒數），長度與畫面一致；分離期間鏡頭速度鎖定。
- 已分離原聲的鏡頭可 `freeze`：跨過定格點的原聲在該處切開，後段與之後同素材的原聲一律後移定格長度（不看連動開關）。
- 已分離原聲的鏡頭可 `reverse`：只換畫面，原聲照常順向播放；`restore` 以素材檔比對，倒放版本視同原始素材。
- `freeze` 只能用在影片鏡頭與上方影片片段（圖片不行）；上方片段同一軌後面 5 秒內有其他片段時回 400，同一軌後面的片段不會移動。`reverse` 只能用在影片鏡頭。
- `roll`、`slip`、`slide` 只作用在畫面軌，`by` 以時間軸秒數計（變速鏡頭的素材移動量是 `by` 乘速度）。`roll` 不能用在最後一個鏡頭，`slip` 只能用在影片鏡頭，`slide` 要前後都有鏡頭；已經移到底時回 400「已經到底了」。三個指令只動畫面：字幕、音訊、上方畫面都不連動（不看 `link`）；用到的鏡頭有原聲時先分離（同 `detach`，放在一條那段時間空著的原聲列，沒有就開新列），聲音留在原位，分離與修剪算一個復原步驟；已分離的原聲不跟著移動。
- 切點離片段邊緣太近（0.1 秒內，圖片 0.2 秒內）時不能 `split`、`trim`。

#### 3.7.1 防抖設定

`stabilize`、`stabilizeShots` 的 `settings`（預設用 FFmpeg 的 libvidstab 兩段處理：先分析晃動，再平滑鏡頭路徑；`engine` 為 `gyro` 時改用 Gyroflow，見表格後的說明）。缺的欄位用預設值補上，數字超出範圍會被夾住；欄位名稱打錯或選項不在清單裡回 400。做好的版本把完整設定記在 `source.settings`（版本或素材上），之前沒有設定就做好的版本視同預設值。畫面分析做的版本另記 `source.zoom`：整段放大了幾 %（`optzoom` 為 1 時讀 libvidstab 自己算的 Final zoom，為 0 時就是 `zoom`；`optzoom` 為 2、陀螺儀版本與舊版做的版本沒有這個欄位）。APP 的防抖設定區顯示這個值，超過 10% 時提醒降低平滑度或取消防抖。

畫面分析的兩段與 3.7.2 的晃動量測：ffmpeg 有 h264_nvenc 又列得出 `cuda` 硬體解碼時，輸入加 `-hwaccel cuda`（NVDEC 解碼，影格回到系統記憶體，濾鏡不變；NVDEC 不支援的串流如 H.264 4:2:2 10 位元由 ffmpeg 自動改軟體解碼）。防抖版本用「設定 › 系統」的編碼器（`auto`，預設 NVENC）以 `high` 畫質編碼，硬體編碼失敗時改用 libx264 slow CRF 18、軟體解碼重做。libvidstab 沒有 GPU 版，處理時間由它決定；GPU 只減少 CPU 用量（4K 59.94 實測 8 秒：量晃動 36.1 → 7.4 CPU 秒，產生防抖版本 484.6 → 162.9 CPU 秒），NVENC 版本的位元率約等於匯入檔（實測約 117 Mbps）。GPU 與 CPU 解碼量到的每格位移相同。

| 欄位 | 範圍 | 預設 | 說明 |
|---|---|---|---|
| `shakiness` | 1~10 整數 | 5 | 晃動程度：晃得越厲害、鏡頭動得越快就調高（分析較慢） |
| `accuracy` | 1~15 整數 | 15 | 分析精度，不會低於 `shakiness` |
| `stepsize` | 1~32 整數 | 6 | 搜尋步距（像素），越小越準越慢 |
| `mincontrast` | 0~1 | 0.25 | 對比低於這個值的區塊不拿來追蹤 |
| `tripod` | 布林 | `false` | 腳架模式：鎖定第一格的構圖 |
| `smoothing` | 0~300 整數 | 15 | 前後各取幾格平均鏡頭路徑，越高越穩；0 等於鎖住不動 |
| `optalgo` | `opt`、`gauss`、`avg` | `opt` | 鏡頭路徑演算法 |
| `maxshift` | -1~500 整數 | -1 | 每格最大位移（像素），-1 不限 |
| `maxangle` | -1~3.14 | -1 | 每格最大旋轉（弧度），-1 不限 |
| `crop` | `keep`、`black` | `keep` | 移動後露出的邊緣：沿用前一格，或填黑 |
| `relative` | 布林 | `true` | 相對前一格計算（腳架模式時 libvidstab 自動改成絕對） |
| `optzoom` | 0、1、2 | 1 | 0 不自動放大，1 固定放大到看不到黑邊，2 跟著晃動動態放大 |
| `zoom` | -100~100 | 0 | 額外放大百分比，負值縮小 |
| `zoomspeed` | 0~5 | 0.25 | `optzoom` 為 2 時每格最多放大的百分比 |
| `interpol` | `no`、`linear`、`bilinear`、`bicubic` | `bilinear` | 內插方式 |
| `sharpen` | 0~2 | 0.8 | 防抖後的銳利化（unsharp 亮度強度，色度取一半），0 不處理 |
| `engine` | `vidstab`、`gyro` | `vidstab` | `vidstab` 用上面這組設定分析畫面；`gyro` 用 Gyroflow 讀相機原始檔的陀螺儀資料 |
| `gyroSmooth` | 0.05~1 | 0.5 | `engine` 為 `gyro` 時的平滑度（Gyroflow 的 smoothness），越高越穩 |

`engine` 為 `gyro` 時只看 `gyroSmooth`，其他欄位一律存成預設值（兩組設定只差在 vidstab 欄位時視為同一組）；`engine` 為 `vidstab` 時 `gyroSmooth` 存成預設值。陀螺儀防抖的做法：

- 要先在「設定 › 依賴元件」安裝 Gyroflow（`/api/system/deps/install` `{"id": "gyroflow"}`，裝在 `data/tools/gyroflow`；裝在 `C:\Program Files\Gyroflow` 的也會用），沒有時回 503。
- APP 匯入的影片沒有陀螺儀資料，所以依匯入時的檔名（`source.name`，去掉副檔名）到專案的相機原始檔資料夾找同名的 `.MXF`、`.MP4`、`.MOV`（不分大小寫，往下找 3 層）。資料夾存在專案設定 `settings.gyroFolder`（`project.update` `{"patch": {"settings": {"gyroFolder": "F:/拍攝/FX6"}}}`）。找到的檔案要影格率相同、長度差在一格內、讀得到陀螺儀資料；沒填資料夾回 400、資料夾或檔案不存在回 404、檔案不符回 422（訊息列出每個候選檔與原因）。
- Gyroflow 只做鏡頭用到的範圍（從那一格或前一格開始，起點記在 `source.start`，修剪點跟著移），輸出縮到專案畫面大小以內（不放大），再用 ffmpeg 重新編碼，聲音取自 APP 裡的原始影片同一段，所以和原片同步。做好的版本另記 `source.original`（用到的相機原始檔路徑）。

```python
# 晃得厲害的手持鏡頭：更穩、多放大一點、不銳利化；做完才回傳
vc.stabilize(pid, shot_id, settings={"shakiness": 8, "smoothing": 40, "zoom": 5, "sharpen": 0})
# 原本該是固定機位的鏡頭
vc.edit(pid, "stabilize", id=shot_id, on=True, settings={"tripod": True})
# 陀螺儀防抖（相機原始檔資料夾先存在專案設定）
vc.ops(pid, [{"op": "project.update", "patch": {"settings": {"gyroFolder": "F:/拍攝/FX6"}}}])
vc.stabilize(pid, shot_id, settings={"engine": "gyro", "gyroSmooth": 0.6})
```

範例：把第 20 到 25 秒的配樂降 6dB，再讓上方圖片在 29 到 30 秒淡出。`in` 是 Python 保留字，要用 `**{...}` 傳。

```python
tl = vc.timeline(pid)
music = next(i for i in tl["items"] if i["type"] == "audio" and i["name"] == "配樂")
vc.edit(pid, "volume", type="audio", id=music["id"], db=-6, **{"in": 20, "out": 25})
logo = next(i for i in tl["items"] if i["type"] == "overlay")
vc.edit(pid, "keyframe", type="overlay", id=logo["id"], t=29)
vc.edit(pid, "keyframe", type="overlay", id=logo["id"], t=30, values={"opacity": 0})
```

#### 3.7.2 自動防抖

`POST /api/projects/{pid}/auto-stabilize` 量每個影片鏡頭與上層攝影機片段實際用到那段的晃動，達門檻的自動防抖，一個復原步驟：

| 欄位 | 說明 |
|---|---|
| `ids` | 鏡頭 id 陣列；不給時是序列上每個影片鏡頭（圖片、生成圖卡不算） |
| `overlays` | 上層片段 id 陣列，或 `true`（每個顯示中的上層攝影機片段：媒體是影片、有長度、沒有透明通道，片段沒停用、所在圖層沒隱藏）。`ids` 與 `overlays` 都不給時量全部鏡頭與全部上層攝影機片段；只給 `overlays` 不量鏡頭；只給 `ids` 不量上層片段；`false` 不量上層片段。清單裡有不存在或不是攝影機影片的片段回 404 |
| `threshold` | 晃動門檻（畫面寬度的百分比，預設 0.3，範圍 0.05~5） |
| `maxZoom` | 防抖最多放大幾 %（預設 10，範圍 0~100），見下方〈放大上限〉 |
| `settings` | 選填：3.7.1 的防抖設定，蓋在自動算出的 `smoothing` 上 |
| `engine` | `vidstab`（預設，畫面分析）、`gyro`（Gyroflow，從相機原始檔）或 `auto`（找得到原始檔的鏡頭用 `gyro`，其他用 `vidstab`；沒裝 Gyroflow 時全部用 `vidstab`） |
| `gyroFolder` | 選填：相機原始檔資料夾，同時存成專案的 `settings.gyroFolder`（同一個復原步驟）；不給時用專案已存的 |
| `dryRun` | `true` 時只回報告，不改專案、不送工作 |
| `label` | 復原步驟名稱（預設「自動防抖」） |

APP 的「自動防抖：晃動量測結果」視窗先用 `dryRun` 量，套用時把仍勾選的片段分成 `ids`（鏡頭）與 `overlays`（上層片段）兩個清單送出，兩個都空時不送。

晃動的量法：用 libvidstab 的動態分析（640 寬）讀鏡頭用到的那段，每格的局部位移去掉頭尾各四分之一再平均（走過畫面的人影響較小），累加成鏡頭路徑，和前後各約 0.5 秒的平均路徑相比，取差值的均方根。穩定的平移、推軌讀成 0，只算手持的抖動。這組活動 4K 素材量到的參考值：腳架 0.03~0.2%、穩定手持 0.3~0.5%、邊走邊拍 0.6~1.2%。

達門檻的鏡頭用 `smoothing` = 每秒格數（前後各約 1 秒）防抖：試拍時 1.19% 的鏡頭降到 0.16%，預設 15 格只降到 0.57%。已經防抖的鏡頭量原始素材，另回 `residual`（防抖版本自己的晃動）；設定相同時不重做，設定不同時改用新設定重做。

放大上限：`optzoom` 為 1 時整段用同一個放大倍率裁掉黑邊，倍率由鏡頭路徑離平滑路徑最遠的地方決定，所以搖鏡、跟拍時放大得多（實測一鏡到底的跟拍放大到 25%～150%，人物被裁）。量晃動時順便用同一份動態資料預估每個平滑度要放大多少（鏡頭路徑減去高斯平滑路徑，去掉頭尾各 1% 的格，取最大位移的兩倍；8 段手持與跟拍、24 組設定和 libvidstab 自己算的 Final zoom 差 1 個百分點以內，一次差 2 點），預估用的是防抖版本實際要做的範圍（鏡頭用到的部分前後各多 1 秒，libvidstab 的放大倍率是整個版本一起算，前後多出的這段在搖鏡也算），晃動仍只看用到的部分。依序試前後各 1 秒、0.5 秒、0.25 秒（29.97 fps 是 30、15、7 格），用第一個加上 `settings.zoom` 後不超過 `maxZoom` 的；都超過時不防抖（`decision` 為 `pan`），已防抖的換回原始素材（`reason` 結尾「取消現有防抖」）。`settings` 指定 `smoothing` 或 `tripod` 時只試那一個；`optzoom` 不是 1、陀螺儀防抖不預估。預估只看鏡頭路徑的平移，不含旋轉。

已防抖的鏡頭看現有版本的放大（`zoomNow`：有 `source.zoom` 用它，沒有時用同樣方法估現有版本自己的範圍）。修剪前做的長版本放大可能遠超過新版本：設定相同且 `zoomNow` 不超過 `maxZoom` 才算 `done`；超過時從原始素材重做一個只涵蓋用到範圍的版本（`reason` 有「現有防抖放大 X%，重做」）；現有版本範圍已經剛好、設定也相同時不重做，`done` 的 `reason` 寫明超過上限。低於門檻的已防抖鏡頭保留現有版本，放大超過上限時 `reason` 寫明。

量過的範圍記在記憶體裡（依檔案路徑、修改時間、大小、起點與長度，最多 2048 段，重開 APP 清空），先 `dryRun` 再套用不會量第二次；檔案換了（例如重新匯入）會重量。

量測解析度：libvidstab 的局部位移是整數像素（640 寬時 1 格 = 畫面寬 0.16%），一半以上的位移欄位是 0 時，該格讀成 0。防抖後每格位移不到 1 像素的鏡頭，`residual` 會是 0.00，代表「低於量測解析度」，不是完全靜止。門檻 0.3% 約等於 2 像素，判斷不受影響。

回 `{"changed", "rev"?, "label"?, "jobs": [...], "shots": [{"id", "name", "overlay"?, "decision", "reason", "jitter", "speed", "frames", "fps", "threshold", "maxZoom", "zooms", "zoom"?, "zoomNow"?, "stabilized", "residual"?, "settings"?, "original"?, "job"?}]}`。`zooms` 是每個試過的平滑度預估要放大的 %（`[{"smoothing", "zoom"}]`，長的在前），`zoom` 是用到那組的預估放大（含 `settings.zoom`；`pan` 時是最短平滑度仍要的放大；`done` 時是現有版本的放大）。`zoomNow` 是已防抖鏡頭現有版本的放大（`optzoom` 不是 1 或陀螺儀版本時為 `null`）。`decision`：`stabilize`（防抖，`job` 為 `true` 時版本還在背景產生，片段先播原始素材）、`steady`（低於門檻）、`done`（已用這組設定防抖）、`pan`（鏡頭在搖或跟拍，平滑度最短仍超過 `maxZoom`，不防抖；`stabilized` 為 `true` 的換回原始素材）、`short`（少於 8 格，無法判斷）、`nogyro`（`engine` 為 `gyro` 但這個鏡頭找不到可用的相機原始檔，`reason` 是原因，鏡頭不動）。`overlay` 為 `true` 的是上層片段（`id` 是上層片段 id，防抖版本放進素材庫，同 3.7.1 的上層片段防抖）。`original` 是陀螺儀防抖用到的原始檔路徑。`engine` 為 `auto` 時找不到原始檔的鏡頭改用畫面分析，`reason` 後面附註原因。`threshold`、`maxZoom` 不是數字或 `engine` 不在清單時回 400；ffmpeg 沒有 libvidstab 時回 501；`engine` 為 `gyro` 但沒裝 Gyroflow 時回 503。

晃動一律從畫面量（兩種引擎同一個門檻）；已用畫面分析防抖的鏡頭以 `gyro` 執行時改用陀螺儀重做（`reason` 結尾「改用陀螺儀重做」）。陀螺儀版本的 `residual` 也是用畫面量的：鏡頭 17（FX6 4K 邊走邊拍，原始 0.99%）的 Gyroflow 版本剩 0.13%，畫面分析版本剩 0.11%。

```python
rep = vc.auto_stabilize(pid, dry_run=True)          # 先看每個鏡頭晃多少
vc.auto_stabilize(pid, wait=True)                   # 整支片，等防抖版本做完
vc.auto_stabilize(pid, [sid], threshold=0.2, settings={"zoom": 3})
vc.auto_stabilize(pid, engine="auto", gyro_folder="F:/拍攝/FX6", wait=True)  # 有原始檔的用陀螺儀
```

#### 3.7.3 多機位

同一個時間有好幾台攝影機在錄時，用素材的 `sync`（第 2 節）把每個檔排到同一條時鐘上，再用下面四個 `/edit` 指令切換畫面與聲音。畫面與聲音分開切，各自一個復原步驟。先跑一次 `mcsync` 背景工作（第 5 節）比對聲音寫入 `sync`；聲音對不上的檔用 `mcSyncFromOverlay` 或 `mcNudge` 手動對齊。

| cmd | 參數 | 說明 |
|---|---|---|
| `mcPicture` | `t`、`mediaId`（素材 id，或 `"main"`）、`whole`（選填，`true` 整段）、`id`（選填，跟 `whole: true` 一起給：選取的機位片段 id） | 從 `t` 到下一個切換點的畫面改用這個機位；`whole: true` 時範圍是 `id` 這個機位片段（機位軌上的上層片段，或 `mc_camsound` 上的音訊片段）從頭到尾，超出鏡頭的部分不算，鏡頭取片段內離 `t` 最近的那一格；沒給 `id` 時是 `t` 前一個切換點到下一個切換點（`t` 離切換點一格內時從切換點算）。那台只錄到這段的一部分時縮到它錄到的部分，其餘不動，回傳加 `"partial": true`，`label` 註明「X 機只錄到其中 N 秒」。切換點是鏡頭頭尾與機位軌（`cam` 有值的軌道，或名稱是「B 機」「CAM B」這類的軌道）上片段的頭尾；`t` 離切換點一格內時從切換點算。放在該機位的機位軌（沒有時把同名軌道標上 `cam`，再沒有就在最上方新增「X 機」軌），先刪除或修剪這段範圍內所有機位軌片段，再加一段上層片段：素材有蓋到這段的防抖版本時用最新的那個，`volume` 0，位置、大小、調色、裁剪、旋轉、滿版沿用同一台攝影機最近的片段（沒有時置中放滿畫面），速度照兩台的時鐘速率比；跟左右同一個檔、接得上的片段直接合併。`"main"` 是刪掉這段範圍內的機位軌片段，回到鏡頭本身的畫面 |
| `mcAudio` | `t`、`mediaId`（素材 id，或 `"main"`）、`whole`、`id`（選填，同 `mcPicture`） | 從 `t` 到下一個切換點的聲音改用這個機位；`whole: true` 的範圍同 `mcPicture`（沒給 `id` 時看聲音的切換點）。切換點是鏡頭頭尾與 `mc_camsound` 音軌（時間軸顯示「機位聲音」）上片段的頭尾。加一段音訊 `{"name": "X 機聲音", "track": "mc_camsound", "speech": true, "channel": {"stream": 0, "mono": true}, "fadeIn": 0.03, "fadeOut": 0.03}`，`speed` 照時鐘速率比（1 時不寫），音量依兩個檔的 `sync.loud` 補到跟鏡頭本身一樣大：差不到 3 dB 時用鏡頭的 `volume`；差 3 dB 以上時用壓縮器只放大不壓縮（`comp.ratio` 1、`inGain` 最多 30 dB、不夠再加 `makeup`，合計最多 60 dB，開 `limiter` 於 −1 dB）；任一邊沒有 `loud` 時只用鏡頭的 `volume`。鏡頭本身的原聲在這段範圍用 `gainKeys` 靜音（前後 `MUTE_RAMP` 漸變），切回 `"main"` 時刪掉這段的機位聲音並拿掉這些靜音關鍵幀 |
| `mcNudge` | `mediaId`、`delta`（秒，±10 內、不為 0） | 微調一個檔的對齊：`sync.t0` 加 `delta`（正數是這台的畫面延後），原本跟下方鏡頭同步（誤差 0.5 秒內）的上層片段與機位聲音一起移動 `in`（音訊同時移 `out`），讓它們跟著新的對齊；`in` 會小於 0 的片段不動。面板的 ‹ › 一次送一格（`1 / fps`） |
| `mcSyncFromOverlay` | `id`（上層片段 id） | 照上層影片片段現在的位置對齊它的整個檔：片段第一格跟下方鏡頭同一時刻。下方鏡頭的素材還沒有 `sync` 時一起寫一個（放在已對齊的檔之後 10000 秒）；這個檔的 `cam` 跟主機位一樣時改成加「2」。用在聲音比對不出來（例如 B 機收不到人聲）、但已經手動對準過的片段 |

限制（違反時回 400 與中文說明）：

- `t` 要落在鏡頭上，鏡頭的素材要有 `sync`（「這個鏡頭的素材還沒對齊機位：先在多機位面板按「對齊機位」」）；`t` 在鏡頭最後一個切換點時回「播放頭在鏡頭結尾，請往前移再切換」。
- `mediaId` 的素材要有 `sync`；選到鏡頭本身的檔時回「這是鏡頭本身的素材，請選「主機位」」；那台在 `t` 沒有畫面、剩不到 0.1 秒、或時鐘速率比不在 0.25~4 時回錯誤。範圍會縮到那台的檔結束為止。
- 已經是同一個機位（同一個檔、同一個位置）時回「這段畫面已經是 X 機」「這段聲音已經是 X 機」；`"main"` 但範圍內沒有機位片段時回「這段畫面已經是主機位」「這段聲音已經是主機位」。
- `whole`：要是 `true` 或 `false`；那台在這段錄到不到 0.1 秒時回「X 機在這段沒有錄到」。`id` 只能跟 `whole: true` 一起給，而且要是機位軌上的片段或 `mc_camsound` 上的片段，否則回「選取的不是機位片段…」。
- `mcAudio`：原聲已分離的鏡頭不能切（先還原原聲）；選到沒有聲音的檔回「X 機這個檔沒有聲音」。
- `mcSyncFromOverlay`：只能用影片片段，下方要有影片鏡頭、不能是同一個檔，片段速度跟鏡頭差超過 2% 時不行。
- 切換用的上層片段與 `mc_camsound` 片段都是一般片段，可以照常修剪、刪除、調整；拖離同步位置後，`mcNudge` 就不會帶著它移動。

```python
vc.wait(vc.job("mcsync", pid)["id"])                       # 比對聲音，寫入 sync
vc.edit(pid, "mcPicture", t=82.0, mediaId=cam_c)            # 畫面切到 C 機
vc.edit(pid, "mcPicture", t=82.0, mediaId=cam_b, whole=True, id=clip_c)  # 選取的 C 機片段整段換成 B 機
vc.edit(pid, "mcAudio", t=82.0, mediaId=cam_b)              # 聲音用 B 機
vc.edit(pid, "mcAudio", t=82.0, mediaId="main")             # 聲音切回鏡頭本身
vc.edit(pid, "mcNudge", mediaId=cam_b, delta=1 / 29.97)     # B 機延後一格
```

### 3.8 畫面分析與自動白平衡、曝光

`POST /api/projects/{pid}/analyze` 量一格畫面，不改專案：

| 欄位 | 說明 |
|---|---|
| `shot` + `t` | 鏡頭與片段內的秒數（時間軸上從片段開頭算） |
| `at` | 或給時間軸秒數，取那裡的鏡頭 |
| `overlay` + `t`、`media` + `t` | 或上方片段、素材庫項目（`t` 是檔案秒數）；上方片段的 `current`、`graded` 用它自己的 `grade` |
| `x`、`y`、`size` | 選填：另外量這塊方框（畫面比例），當成白平衡的取樣點 |
| `wb`、`exposure` | 建議值要算白平衡、曝光（預設都 `true`，不能都關）；`wb` 給 `"auto"` 時自動判斷要不要校正（見下方） |
| `target` | 亮度中位數目標 0.2~0.7（預設 0.45，越高越亮），或 `"auto"`：人物鏡頭把臉部拉到 0.47，場景鏡頭保留自己的亮度，但拉進 0.42~0.60；給數字時人物鏡頭也以臉部對準這個數字 |
| `subject` | 曝光以什麼測光：`"auto"`（預設）中景、近景以人臉為準，遠景與找不到人臉的畫面以整體畫面為準；`"scene"` 一律以整體畫面為準（見下方） |
| `strength` | 白平衡校正強度 0~1（預設 0.6） |
| `current` | 建議值以這組 `wb` 為底（預設是鏡頭現在的 `grade.wb`），沒算的欄位照留 |
| `graded` | `true` 時另回 `graded`：經過鏡頭自己調色後的統計 |
| `basis` | `"graded"` 時建議值以調色後的畫面計算（給疊在上面的調整圖層用） |

回 `{"shot"|"item", "t"|"fileTime", "width", "height", "stats", "region"?, "graded"?, "suggest"}`。`stats` 是 `{"mean": [r, g, b], "p01", "p50", "p99", "max99", "clipHigh", "clipLow"}`（0~1；`max99` 是每點最亮色版的第 99 百分位，`clipHigh` 是過曝比例）；`suggest` 是可直接寫進 `grade.wb` 的整組區塊，`decision` 是 `{"wb": "balance"|"neutral"|"stage"|"off", "chroma", "target"?, "subject"?, "face"?, "faces"?, "faceSize"?, "detector"?}`：`subject` 是 `"person"`（以人臉測光，`face` 是臉部亮度中位數）或 `"scene"`；`faces` 是一格裡最多幾張人臉，`faceSize` 是各取樣格最大人臉高度占畫面比例的中位數（沒有人臉的格算 0）；`detector: "missing"` 表示沒有 OpenCV，改以整體畫面測光。

`POST /api/projects/{pid}/auto-color` 自動白平衡與曝光，寫進每個鏡頭（或上方片段）的 `grade.wb`，一個復原步驟：

| 欄位 | 說明 |
|---|---|
| `ids` | 鏡頭 id 陣列；不給時是序列上每個有畫面的鏡頭（有給 `overlays` 時不調鏡頭） |
| `overlays` | 上方片段 id 陣列：同樣量測（人物測光照常），寫進片段自己的 `grade.wb`，只改它自己的畫面；例如 B 機滿版片段對齊下方鏡頭的亮度與色溫。找不到或不是影片、圖片的 id 回 404 |
| `wb`、`exposure`、`target`、`subject`、`strength` | 同 `/analyze` |
| `samples` | 每個鏡頭平均取幾格（預設 3，避開頭尾） |
| `dryRun` | `true` 時只回報告，不改專案 |
| `label` | 復原步驟名稱（預設「自動調色」） |

回 `{"changed", "rev"?, "shots": [{"id", "name", "before", "after", "wb", "decision", "overlay"?}]}`（上方片段的項目有 `"overlay": true`），`before`、`after` 是調整前後的 `stats`，`decision` 同 `/analyze`。曝光的做法刻意保守：黑位最多下壓 0.03（`blacks` 上限 0.3）、亮部增益最多 1.15 倍（`gain` 上限 0.3，以最亮色版計算，飽和的舞台燈不會被推到過曝）、gamma 最多壓暗到 `-0.3`，最後用 gamma 把測光亮度拉到目標；gamma 到上限還不夠亮時，再用 `fill`（最多 0.6）提亮暗部與中間調。已經過曝的畫面不加增益。先前把每個鏡頭拉滿亮度範圍、再用 gamma 壓回中位數的做法，看起來調太多又偏暗，所以改成這組上限。

人物測光：中景、近景看的是人，背景再亮再暗都不該決定曝光。每個取樣格用 OpenCV 內附的 Haar 人臉偵測（正臉、左右側臉，畫面寬 960）找人臉，各取樣格最大人臉高度占畫面比例的中位數（沒有人臉的格算 0）達 5% 時以人臉測光：每張臉量臉部中央的亮度中位數，依臉的高度加權取中位數，拉到 0.47。加權讓大臉多算一點，但單一個誤判的大框（舞台合照裡 Haar 把頭和上半身框成一張臉，中央量到的是西裝和手）壓不過周圍的多張臉；只在三格中一格出現的框也不會讓遠景變成人物鏡頭。偵測框只在中心像膚色、位在畫面上方 60% 內時才算數（Haar 也會框到螢幕上的照片、藍色背板、白光、灰色物件、畫面下方的手或椅子）。遠景（人臉太小）與找不到人臉的畫面以整體畫面測光。數值是用一場室內活動素材對照剪輯師手動調亮的結果調出來的：臉部 0.44~0.52 看起來對，這些鏡頭的整體中位數在 0.58~0.69。沒有 OpenCV（`opencv-python-headless`）時一律以整體畫面測光，伺服器記錄一行警告。限制：背對鏡頭、低頭、側臉角度大、小於畫面 5% 的人臉找不到，會回到整體畫面測光。舞台燈這類強烈色偏會自動降低校正強度，三色增益最大與最小的比例不超過 1.45 倍。

`wb: "auto"` 的判斷：取中間調裡最不飽和的 12% 當成應該是灰色的顏色，算它的色度（色版差除以亮度）。低於 0.06 是已經接近中性，白平衡回到中性不動（`neutral`）；高於 0.20 是刻意的彩色舞台燈，也回到中性保留原色（`stage`）；介於兩者才校正（`balance`）。門檻是用一場室內活動的素材目測調出來的，其他場景請先 `dryRun` 看報告。

```python
vc.auto_color(pid)                                  # 整支片（vc_client 預設 wb、target 都是 "auto"）
vc.auto_color(pid, [sid], target=0.5, wb=False)     # 只把這個鏡頭調亮
seen = vc.analyze(pid, shot=sid, t=1.0, x=0.2, y=0.6, size=0.08)  # 指定白牆取樣
vc.ops(pid, [{"op": "shot.update", "id": sid, "patch": {"grade": {"wb": seen["suggest"]}}}], "白平衡")
```

### 3.8.1 遮罩追蹤

`POST /api/projects/{pid}/shots/{sid}/masks/{index}/track` 讓影片鏡頭的第 `index` 個遮罩（0 起算）跟著它遮的東西移動，寫進該遮罩的 `track`，一個復原步驟（「遮罩追蹤」）：

| 欄位 | 說明 |
| --- | --- |
| `t` | 鏡頭內的秒數（0 是片段開頭），以這一格框裡的畫面當樣板；預設 0 |
| `clear` | `true` 時清掉路徑（「清除遮罩追蹤」），框回到固定 |

做法：把鏡頭的素材從 in 前 0.5 秒解到 out 後 0.5 秒，以專案 fps 取格、依專案的畫框方式（contain／cover）放進畫面、縮成寬 960 的灰階，從 `t` 那一格往後、再往前逐格用正規化相關（OpenCV `TM_CCOEFF_NORMED`）在上一格位置附近找樣板；分數低於 0.45 算跟丟，框停在上一格的位置。位置做 5 格中位數去跳點，再簡化成誤差半個分析像素內的直線段。回 `{"changed", "rev", "points", "frames", "lost", "score"}`：`points` 是存下的點數、`frames` 是追了幾格、`lost` 是跟丟的格數、`score` 是最低相關分數。框裡畫面太平（標準差低於 2）回 400；鏡頭是圖片回 400；沒有 OpenCV 回 500。

匯出時框的左上角是 `x + dx`、`y + dy` 在素材時間 `in + t × speed` 的值（夾在畫面內、取偶數像素），預覽用同一條路徑。之後改框的 `x`、`y`，整條路徑跟著平移；修剪或改速度不必重追（超出追蹤範圍的時間停在端點）。

```python
vc.ops(pid, [{"op": "shot.update", "id": sid, "patch": {"masks": [{"x": 0.93, "y": 0.745, "w": 0.06, "h": 0.03, "mode": "blur"}]}}], "浮水印遮罩")
vc.post(f"/api/projects/{pid}/shots/{sid}/masks/0/track", {"t": 1.5})
```

### 3.8.2 對齊主機位色調

B 機、C 機這類上層軌的攝影機片段跟主機位色溫、色調不一樣時，量測同一時刻兩機的畫面，每個檔擬合一組色溫、色調。分兩步：背景工作 `camcolor`（第 5 節）只量測、寫報告，不改專案；看過報告後 `POST .../cam-color/{job}/apply` 才寫入勾選的片段。

```python
job = vc.post("/api/jobs", {"kind": "camcolor", "pid": pid, "payload": {"overlays": [oid], "expand": "file"}})["job"]
# 等 job 完成（GET /api/jobs/{jid}）
report = vc.get(f"/api/projects/{pid}/cam-color/{job['id']}")
ids = [c["id"] for f in report["files"] for c in f["clips"] if c["check"]]
vc.post(f"/api/projects/{pid}/cam-color/{job['id']}/apply", {"ids": ids, "label": f"對齊主機位色調 {len(ids)} 段"})
```

payload：

| 欄位 | 說明 |
|---|---|
| `overlays` | 上層片段 id 陣列（必填）；只算啟用中、素材是影片的片段，一個都沒有時 404 |
| `expand` | `none` 只比這些片段；`file` 擴大到時間軸上用到同一個檔（含從它做出來的防抖版本）的所有上層片段；`camera` 擴大到檔名同機位（`CAM_B_...`、`C1312`）的所有上層片段。直接送 `/api/jobs` 時預設 `none`，對話框與 AI 助理預設 `file` |
| `mask` | `neutral`（預設）只比兩機都拍到的白色、灰色物體（CIELAB 彩度 < 15、L > 55、畫面下方 55%）；`mid` 用整個畫面的中間調 |
| `sat` | 預設 `true`：兩機都拍到草地時，每個檔加一個飽和度讓綠色濃淡一致 |
| `refitHand` | 預設 `false`：主調色的 `temp`、`tint` 已經不是預設值（手調或先前套用過）的片段只量測不改；`true` 時也重新擬合 |

做法：每段在長度的 1/4、1/2、3/4 處抽這段和同一時刻主層鏡頭的畫面（480×270，主層鏡頭照它自己的 `grade`，上層片段從自己的原始畫面開始：白平衡區塊歸零、取樣改回中性）。先比兩格的細節比例（亮度梯度超過 0.1 的像素占比），差到 0.6 倍以外表示拍的東西不一樣（特寫、淺景深），這段不單獨量測。能比的段以白灰物體的 a\*、b\* 中位數擬合整個檔的色溫、色調（先寬後嚴兩次遮罩），每段再往整檔數值拉；不能比的段用整檔數值，整個檔都沒有能比的段時借同機位其他檔的中位數（預設不勾）。擬合後殘差沒有變小的段標 `skip`。報告與每段一張比對圖存在 `media/cache/camcolor/<job id>/`，保留最新 6 次。

`GET /api/projects/{pid}/cam-color/{job}` 回報告（不改專案）：`{"version", "options", "mask", "tol", "summary", "files"}`。`tol` 是看不出差別的色差（2.0，Lab ab）；`summary` 是各狀態段數加 `clips`（總段數）、`checked`（建議套用的段數）。`files` 每個檔 `{"id", "name", "camera", "source", "from"?, "temp", "tint", "sat", "now", "after", "grassNow", "grassAfter", "samples", "wbSamples", "grassSamples", "checkOnly", "clips"}`：`source` 是 `fit`（這個檔自己量出來）、`camera`（借 `from` 列出的同機位檔）或 `null`（沒有數值）；`now`、`after` 是套用前後跟主機位的 `[Δa*, Δb*]` 中位數，`grassNow`、`grassAfter` 是草地彩度比（1 是一樣）。`clips` 每段 `{"id", "start", "length", "status", "label", "reason", "check", "detail", "times", "was", "set", "now", "after", "image", "applied"?, "stale"?}`：`status` 是 `fit`（量測擬合）、`file`（用整檔數值）、`camera`（用同機位其他檔數值）、`set`（已調過，保留）、`skip`（不建議），`reason` 是原因；`check` 是建議勾選；`detail` 是細節比例；`was`、`set` 是目前與建議的 `{"temp", "tint", "sat"}`（沒有建議時 `set` 是 `null`）；`image` 是比對圖檔名（沒有能比的畫面時 `null`）。片段的 `grade` 已經等於建議值時多帶 `"applied": true`；片段刪除了，或量測之後 `grade` 又改過時多帶 `"stale"`（原因），兩種的 `check` 都是 `false`。報告不存在或已被清掉時 404，`job` 含英數、`-`、`_` 以外的字元時 400。

`GET /api/projects/{pid}/cam-color/{job}/image?clip=<id>` 回這段的比對圖（JPEG，每列一個取樣點，三欄依序是目前、建議、主機位；寬 960）。沒有圖時 404。

`POST /api/projects/{pid}/cam-color/{job}/apply` 寫入勾選的片段，一個復原步驟：本文 `{"ids": [片段 id], "label"?}`（`label` 預設「對齊主機位色調」）。每段寫進報告量測時算好的整份 `grade`（主調色的 `temp`、`tint`，白平衡區塊的取樣改回中性、亮度保留、`temp`、`tint` 歸零、`sat` 設成量測值；其他欄位照量測當時）。不在報告裡、片段已刪除、沒有建議值、已經是建議值、量測之後 `grade` 又改過的段跳過並列在 `skipped`。回 `{"changed", "rev", "applied": [片段 id], "skipped": [{"id", "reason"}]}`；全部跳過時 400（訊息列出前 5 段原因），`ids` 不是陣列時 400。

限制：門檻只用戶外日光（Sony A7M5 對 A7M4）調過；過曝的白色物體會被當成偏色，主層鏡頭本身偏色時上層片段會跟著偏。需要 numpy，沒有時送工作回 503。

## 4. 匯入檔案

```
POST /api/projects/{pid}/upload?name=<檔名>&target=shot&shot=<shot_id>
本文：檔案原始位元組，需帶 Content-Length，單檔最多 64 GB（超過回 413）
→ {"job": {...}}   # ingest 工作，用 GET /api/jobs/{jid} 等它完成
```

| 參數 | 說明 |
|---|---|
| `name` | 必填，副檔名決定類型 |
| `target` | `library`（素材庫，預設）、`shot`（成為該鏡頭使用中的版本）或 `relink`（重新連結）或 `overlay`（更換上方畫面片段的檔案） |
| `shot` | `target=shot` 時指定鏡頭 |
| `fit` | `target=shot` 時取代鏡頭的影片（ED-31）：`keep` 保留鏡頭在時間軸上的長度，新檔從 0 秒取同樣長度（新檔不夠長時整段放入）；`full` 整段放入，鏡頭長度變成新檔長度除以 `speed`。只接受影片，圖片或聲音回 400「取代片段請選影片檔」，其他值回 400「取代方式不正確」。工作完成時的 `message` 說明結果（例如「已保留原長度 2.00 秒」），舊版本留在鏡頭的版本裡。不給時照一般 `target=shot` 處理 |
| `media` | `target=relink` 時指定要換檔的素材，或鏡頭的版本（`t_...`，LB-10）。新檔要和原素材同類（圖片、影片、聲音），不同類回 400；代號不變，從同一個檔匯入的鏡頭版本一起換，鏡頭的修剪不動，可以復原，舊檔留在專案資料夾。工作結果是 `{"mediaIds": [...]}`，換的是版本時是 `{"takeIds": [...]}` |
| `overlay` | `target=overlay` 時指定要更換畫面的上方畫面片段（ED-33）。只接受圖片或影片（聲音回 400「更換畫面請選圖片或影片檔」），片段不存在回 404。新檔加進素材庫，片段的 `mediaId` 改指向它，其他欄位不動；名稱和舊檔名相同時跟著換成新檔名；換成影片時 `in + length × speed` 超過新檔長度就把 `in` 設 0，仍不夠時 `length` 縮成新檔長度除以 `speed`。這一步可以復原，工作完成時的 `message` 說明結果（例如「已換成「v2.png」」），工作結果是 `{"mediaIds": [新素材]}`。片段在工作完成前被刪掉時，新檔只留在素材庫 |
| `track`、`start`、`layer` | 放到時間軸的音軌或上層軌，`start` 為序列秒數 |
| `log` | 影片的 Log 色彩還原（CL-01）：`auto`（預設）讀 Sony 檔案裡的拍攝資料（CaptureGammaEquation／CaptureColorPrimaries）或 HLG 標記，認出來就還原成 Rec.709；`off` 不還原（仍記下認出的格式）；或指定曲線，可加色域 `曲線:色域`。曲線：`slog2`、`slog3`、`vlog`、`clog`、`clog2`、`clog3`、`flog`、`flog2`、`nlog`、`dlog`、`logc3`、`hlg`；色域：`sgamut`、`sgamut3`、`sgamut3cine`、`vgamut`、`cinema`、`fgamut`、`bt2020`、`dgamut`、`awg3`、`bt709`，不給色域時用曲線常見的那個（例如 `slog3` 配 `sgamut3cine`）。格式不認得回 400「Log 格式不正確…」。還原的素材一律保留相機原檔並做預覽檔（IM-11，見下方支援格式說明），預覽檔從 10 位元原檔一次還原並轉成 H.264 4:2:0，素材與版本多一個 `log` 欄位 `{"curve", "gamut", "label": "S-Log3 / S-Gamut3.Cine", "source": "metadata"或"manual", "restored"}`；不是 Log 的影片沒有這個欄位。陀螺儀防抖的複本也會套同一個還原 |
| `audioTrack` | 聲音檔放到時間軸時指定音軌：`voice`（配音軌）或某條音軌的代號（該軌片段的 `track`）。那段時間該軌已有聲音就改成自成一條音軌；代號格式不對回 400「音軌代號不正確」 |
| `soundOnly` | `1` 時影片檔只取聲音：轉成 AAC 256k 的 `<原檔名>.m4a`，以聲音素材放進素材庫，影片本身不匯入，不產生鏡頭。`target` 只能是 `library`，搭配 `track=1&start=秒`（可加 `audioTrack`）放上音軌。來源有多條音軌時取前 30 秒平均音量最大的一條；聲音比畫面晚開始時補上開頭的靜音。聲音檔照一般匯入，圖片回 400「只取聲音請選影片或聲音檔」。影片沒有聲音軌時工作失敗，`error` 是「這個影片沒有聲音軌，沒有加入音軌」 |

支援格式：影片 .mp4 .webm .mov .mkv .m4v .avi .mxf；圖片 .png .jpg .jpeg .webp .bmp .gif；聲音 .mp3 .wav .m4a .aac .flac .ogg .opus。聲音不能放進鏡頭。.mp4、.m4v、.webm 裡是 h264／vp8／vp9／av1 且 yuv420p 時原檔保留；其他情況轉成 MP4：畫面已是這幾種編碼與 yuv420p（例如 Sony FX6 的 .MXF）只換外殼、畫面不重新編碼（`-c:v copy`），否則（以及要還原 Log 的影片）保留相機原檔，另做一份 H.264 預覽檔（IM-11）：長邊最多 1920（4K 成 1920×1080，比原檔小的不放大），有硬體編碼器時用 NVENC／AMF／Quick Sync 的 standard 畫質，失敗自動改用 libx264。素材與版本的 `file` 是預覽檔，多一個 `original` 欄位（和 `file` 同資料夾的 `<id>.orig.<副檔名>`，相機原檔原封不動）；`width`、`height`、`fps` 是原檔的，`duration`、`hasAudio` 是預覽檔的。輸出、倒轉、防抖、擦除、取一格從 `original` 讀畫面（套同一個 Log 還原），聲音從 `file` 讀；`original` 檔不見時改從 `file` 讀。1/2 預覽檔（`preview2`）直接指向 `file`，不另做。透明影片不保留原檔。打包（.vcpack）一起帶 `original`，解開時沒有原檔就刪掉這個欄位；重新連結會清掉舊的 `original`。來源有多條音軌時，取前 30 秒平均音量最大的一條轉成 AAC，其餘捨棄。

透明背景的 .webm（VP8／VP9 帶 alpha，例如 p5.js 逐格輸出後用 `ffmpeg -c:v libvpx-vp9 -pix_fmt yuva420p` 編碼）原檔保留，放在上層軌時輸出會保留透明，下層畫面透出；素材資料多一個 `alphaCodec` 欄位。放在畫面軌（鏡頭）時透明部分不生效。這一版之前匯入的透明 webm 要重新匯入才會被認出。

新專案會有一個空白鏡頭，把第一支影片 `target=shot` 上傳到它即可；多支影片時先 `shot.add` 新鏡頭再上傳。

`GET /api/projects/{pid}/missing` 回 `{"media": [素材 id, ...]}`：檔案已經不在專案資料夾裡的素材，可以用 `target=relink` 換檔。

Windows 上也可以用系統選檔視窗匯入（AU-09）：`POST /api/projects/{pid}/pick-files` 本文 `{"audio": true}` 只列聲音（視窗標題「加入音訊」）、`{"video": true}` 只列影片（「取代片段」，ED-31）、`{"picture": true}` 只列圖片與影片（「更換畫面」，ED-33），都不給時列影片、圖片、聲音；回 `{"token", "folder", "files": [{"name"}], "skipped": 不符類型的數量}`，取消或沒有符合的檔案時回 `{"files": [], "skipped"}`。再用 `POST /api/projects/{pid}/import-picked?token=<token>&index=<序號>&<同 upload 的參數>` 逐一匯入（複製一份到專案）。token 只保留最近 8 次，過期回 410，檔案被移走回 404，非 Windows 回 501。

從另一個專案複製的片段貼上時，用 `POST /api/projects/{pid}/borrow` 先把這個專案沒有的素材與 take 複製過來：本文 `{"from": 來源專案 id, "media": [素材 id], "takes": [take id], "check"?: true}`（各最多 200 個），這個專案已有的 id 略過。給 `check` 時只回 `{"from": 來源專案名稱, "items": [{"id", "kind": "media"|"take", "name", "fileKind"}], "bytes": 檔案總大小}`，不複製；不給時複製檔案（複製一份，不是連結；同路徑已有內容相同的檔案時沿用，內容不同時檔名加 `-2`、`-3`），回 `{"media": [...], "takes": [...]}`，路徑已換成這個專案裡的位置，來源已不在的附屬檔（縮圖、變速預覽）從紀錄移除，`sync`、`trashed` 不帶過來。專案本身不變：貼上時把這些紀錄用 `media.add`、`take.add` 跟片段放在同一批 ops，一次復原。來源就是這個專案回 400，來源專案不存在、素材或它的主檔案不在回 404，磁碟空間不足（保留 512 MB）回 507。復原後複製進來的檔案留在專案資料夾，由清理移除。

SoundVault 音效庫（位址在設定 `soundvault.url`，預設這台電腦的 `http://127.0.0.1:8766`，頁面不能直接連，由 VC 轉送）：`GET /api/soundvault/assets?q=&kind=music|sfx&sort=&limit=&offset=&tag=&project=` 轉送搜尋，一律附 400 點波形 `peaks`；`GET /api/soundvault/assets/{id}/file?variant=<序號>` 播放音檔（支援 Range）；`GET /api/soundvault/health`。`POST /api/projects/{pid}/soundvault?id=<素材 id>&start=<秒>&audioTrack=<音軌 id>&variant=&gain=&in=&out=&fadeIn=&fadeOut=&keyframes=` 複製音檔進專案並放上時間軸（一律 `track=1`），名稱用中文名（沒有時用英文名），音效沒給 `gain` 時用 0.2，回 `{"job"}`；`in`／`out` 是用到音檔的哪一段（秒，`out` 要大於 `in`），`fadeIn`／`fadeOut` 淡入淡出秒數（0 到 30），`keyframes` 是音量關鍵幀的 JSON（`[{"t": 0, "volume": 0.3}, {"t": 20, "volume": 0.12}]`，`t` 是片段內秒數，要 URL 編碼），放上去就是設好的樣子，不用再送 `audio.update`（`POST /api/projects/{pid}/upload` 放到音軌時也收這幾個參數）。聲音匯入排在自己的佇列（lane `local:audio`，同時 2 個），不會排在 4K 影片匯入後面；同時在 SoundVault 記一筆使用紀錄（專案名稱、時間碼 `HH:MM:SS`、用途「VC 音效」或「VC 配樂」），記錄失敗只寫 log，不影響匯入。SoundVault 沒開回 503（訊息說明如何啟動），素材不存在回 404，檔案不是音檔或版本序號不對回 400。

用另一台電腦的 SoundVault：那台在托盤勾「開放遠端存取（Tailscale）」，按「複製遠端網址」，這邊 `PUT /api/settings {"soundvault": {"url": "https://主機名稱.ts.net:8767"}}`（貼上的網址結尾有 `/` 或 `/guide` 也可以，只存 `https://主機:埠`；格式不對回 400）。之後上面的端點照樣用，差別只在音檔：試聽與加入時從遠端的 `/api/assets/{id}/file[?variant=]` 下載，存在 `data/tmp/soundvault/`（同一個檔案只下載一次，主檔換了會重新下載，超過 512 MB 時刪最久沒用的），再複製進專案，檔名用遠端的 `file_name`。VC 只連設定的位址，遠端回傳的 `file_url` 只取路徑。遠端連不上回 503（訊息說明要確認那台開著遠端存取、兩台登入同一個 Tailscale），下載不完整回 502。`POST /api/soundvault/test` 本文 `{"url"}` 用這個位址測試連線（不儲存），回 SoundVault 的 health 加 `url`（整理後的位址）與 `remote`（是否另一台電腦）；`GET /api/soundvault/health` 也有這兩個欄位。

### 4.1 p5 動畫的文字

p5-comfyui-animation 做的透明 WebM 可以連結它的 p5 頁面，列出片段裡的中文字串、改字後重算換檔。改的字存在素材的 `p5.edits`（字串在原始碼的位置 `at` 與改前改後的寫法，含引號），p5 的檔案只讀不寫。

| 端點 | 說明 |
|---|---|
| `GET /api/projects/{pid}/media/{mid}/p5` | 沒連結時回 `{"linked": false, "segment": 依檔名猜的片段代號, "page", "found"}`：同專案已連結的頁面或它旁邊的 .html（例如 three.html）畫得出這個片段時 `page` 是那一頁、`found` 為 true，否則 `page` 是同專案第一個連結的頁面；連結時回 `{"linked": true, "page", "segment", "file", "line", "texts": [{"file", "at", "line", "original", "text", "edited"}], "stale": [原始碼裡找不到的舊字串]}`，頁面讀不到時 `texts` 是空陣列並帶 `error` |
| `POST /api/projects/{pid}/media/{mid}/p5/link` | `{"page": index.html 完整路徑, "segment": "M04"}` 連結（一個復原步驟，同一頁同一段重新連結時保留改過的字）。同專案其他還沒連結、檔名是片段代號（`M05.webm`）的影片，這一頁或同資料夾其他 .html 畫得出來的，也在同一個復原步驟連上，數量回在 `alsoLinked`；之後匯入素材庫的同類影片也會自動連結。找不到頁面或 `SCENES.<segment>` 時 404；`page` 為 `""` 時取消連結 |
| `POST /api/projects/{pid}/pick-p5-page` | `{"start"}` 開系統選檔視窗，回 `{"page"}`（取消時 `""`）；只有 Windows，其他系統 501 |

重算是 `p5render` 工作：`{"kind": "p5render", "pid", "payload": {"media": 素材 id, "texts": [{"at", "text"}]}}`，`texts` 給全部字串（改回原文的會略過）。用 Edge 或 Chrome 無頭模式依 `?id=<segment>&t=0` 開頁面，等 `window.READY`，逐格呼叫 `window.renderAt(t)`，長度取 `SEG.dur`（沒有時用素材長度），影格率用素材的 `fps`（預設 30），ffmpeg 編成 VP9 帶 alpha 的 WebM 後重新連結素材並更新 `p5.edits`，一個復原步驟（標籤「修改 p5 文字」，文字沒變時是「重算 p5 動畫」）。沒連結時 409，`at` 對不到原始碼的字串時 409，找不到瀏覽器或 ffmpeg 沒有 libvpx-vp9 時 503。頁面從網路載入 p5.js 時要能上網。

移動字卡不用重算：p5 字卡多半是 1920×1080 滿版透明影片（`x 0, y 0, w 1`），位置就是上層片段的 `x`、`y`（畫面寬、高的比例，可為負或超過 1，範圍 -4 到 4），用 `overlay.update` 改。輸出時超出畫面的部分被裁掉，移開後露出的地方是下層畫面，不會有黑邊；重算只換檔，`x`、`y` 照舊。預覽拖曳與方向鍵送出的是同一個 op：`{"op": "overlay.update", "id", "patch": {"x", "y"}}`，標籤「移動 p5 字卡位置」，`coalesce` 為 `"<片段 id>:move"`，連續移動合成一個復原步驟。`x` 或 `y` 有關鍵幀時，`patch` 改成 `keyframes`：只改播放頭那一格（沒有就新增），「整組平移」開啟時全部關鍵幀一起平移；「重設位置」送 `{"x": 0, "y": 0}`，有位置關鍵幀時另外送拿掉 `x`、`y` 的 `keyframes`（只剩時間的關鍵幀一併刪除），標籤「重設 p5 字卡位置」。

## 5. 背景工作

| 端點 | 說明 |
|---|---|
| `POST /api/jobs` | `{"kind", "pid", "shotId", "payload"}` → `{"job": {...}}` |
| `POST /api/jobs/batch` | 一次送多個 |
| `GET /api/jobs?pid=<pid>` | 列出工作 |
| `GET /api/jobs/{jid}` | 狀態、進度 `progress`（0~1）、`message`、`error`、`result` |
| `GET /api/jobs/{jid}/preview` | 執行中的生成工作最新一張即時預覽圖（`previewRev` 每換一張加 1；沒有時 404） |
| `POST /api/jobs/{jid}/cancel`、`/retry`、`/top` | 取消、重試、移到最前。`/retry` 本文可帶 `{"newSeed": true}` 換一個新種子重做（工作沒有種子時 409） |
| `POST /api/jobs/{jid}/move` | `{"before": jid}` 把排隊中的工作移到另一個排隊中的工作前面，`before` 為 `null` 時排到最後；工作已開始或目標不在排隊中時 409。配音工作仍然先跑 |
| `DELETE /api/jobs/{jid}` | 移除已結束的工作 |
| `POST /api/jobs/clear`、`/cancel-all`、`/pause` | 清除已結束、全部取消、暫停佇列（`/pause` 本文 `{"paused": true}` 暫停、`false` 繼續，也會取消夜間排程） |
| `POST /api/jobs/schedule` | 夜間排程 `{"start": 秒, "stop": 秒}`（epoch 秒數，`stop` 選填）：佇列先暫停，到 `start` 開始跑，到 `stop` 再暫停，執行中的工作會做完；`start` 不在未來或 `stop` 不在 `start` 之後時 400；兩個都給 `null` 取消排程（佇列維持暫停）。只排一次，APP 要開著；佇列狀態（`GET /api/jobs` 的 `state` 與 SSE 的 `queue` 事件）多帶 `resumeAt`、`pauseAt`（epoch 秒數，沒有排程時 `null`） |

狀態：`queued`、`running`，結束時是 `done`、`failed`、`canceled`、`interrupted` 其中之一。

設定 `queue.autoRetry`（0~5，預設 0）：因網路錯誤失敗的工作自動重試幾次，每次間隔逐步拉長。

| kind | 用途 | payload |
|---|---|---|
| `ingest` | 匯入檔案 | 由 upload 端點建立，不要直接送 |
| `transcribe` | 語音轉字幕 | `{}`，需要 `shotId` |
| `align` | 語音對齊字幕（6.2 節） | `{"track": "main" 或字幕軌 id}`，不需要 `shotId` |
| `lyrics` | 歌詞對齊（KTV，6.3 節） | `{"text": 歌詞, "language"}`，不需要 `shotId` |
| `export` | 輸出影片 | 見第 7 節 |
| `package` | 打包 ZIP（`fullBackup` 時標題為「匯出專案」） | `{"includeVideos", "includeExport", "fullBackup", "includeP5", "includeMaterials", "folder"}`：`fullBackup` 另外放進 docs/（AI 助理文件）、reviews/（審稿紀錄）、media/clean/ 裡仍在使用的人聲淨化檔；`includeP5`（預設 true，只在 `fullBackup` 時有效）把每個連結的 p5 頁面所在資料夾放進 `p5src/N/`（略過 node_modules、venv、__pycache__ 與隱藏檔，單一資料夾超過 2 GB 或找不到時略過並寫進工作備註），manifest.json 的 `p5Sources` 列出 `[{"from": 原資料夾, "dir": "p5src/N"}]`；`includeMaterials`（預設 false，不需要 `fullBackup`）把專案的素材夾放進 `materials/`，見 7.1 節；`folder` 是這次存放的完整資料夾路徑（不改輸出資料夾設定，相對路徑 400），省略時排入當下就填上專案的輸出資料夾（`settings.exportFolder`，沒有時是共用匯出資料夾），之後改設定不影響已排入的工作 |
| `duplicate` | 建立副本（同 `POST /api/projects/{pid}/duplicate` 加 `"background": true`） | `{"name"}`，不需要 `shotId`；完成後 `result.projectId` 是副本代號，取消時刪掉複製到一半的檔案 |
| `voice` | 文字轉配音 | 依配音引擎設定。`{"captionId"}` 念這句字幕（有 `say` 時念 `say`）。加 `"through": 另一句字幕 id` 時把兩句之間（含）同一人物的字幕連成一段念（AU-16，最多 40 句、1000 字；沒指定人物的字幕併入，人物不同時回 400）：兩個漢字之間的空白讀成逗號（英文、數字旁的空白照留），字幕結尾沒有標點時補逗號；有 `say` 的字幕照 `say` 念，結尾沒有標點時直接接下一句、不補逗號（一句話跨兩句字幕時用）。配音放在第一句開頭、`captionId` 是第一句，媒體 `source.captionIds` 記錄整段的字幕，第二句起的字幕開始時間移到配音念到它自己的字的位置，上一句的結尾跟著接上，最後一句結尾不早於配音結束。`say` 可以多念字幕上沒有的字（例如念出畫面上的標題字卡）：寫在字幕的字前面時，配音提早這麼多開始，字幕仍在念到它的字時出現；寫在後面時，字幕在它的字念完時結束，多念的部分沒有字幕。對整段中任何一句重新配音都會重配整段，取代原本的片段。`{"captionId", "repair": true}` 是「用講師原聲修正」：從同一份講師影片取一段連續講話（不含這句）讓 Audio8Voice 匯入成聲音（每份影片一次，之後重用），用它念出字幕的新文字（有 `say` 時念 `say`）放到配音軌（片段 `volume` 等於這段原聲修正前的音量，壓縮器設定一併沿用）。第一次修正時建立人物「講師原聲（影片名）」，語速 1.0，朗讀參數預填 `pause` 0.58、`comma` 0.31、`treble` 2.5、`loudness` -16（文澤旁白的設定，不含語速）；之後照這個人物的語速與朗讀參數合成，媒體 `source` 記錄 `speed`、朗讀參數與 `say`，跟一般配音一樣用來判斷要不要重新生成。舊版建立、沒有任何朗讀欄位的講師原聲人物，下次修正時補上這組預設（同一步、可復原）；在人物設定清空的欄位（值為 `null`）不會被填回；字幕底下的畫面切成獨立鏡頭、原聲靜音、放慢到新語音的長度（不加速），後面的鏡頭、字幕、配音、投影片、上層畫面、分離的原聲一起往後移。同一句再修正時從原本長度重新配合。需要 Audio8Voice（沒開時會自動啟動，見 9 節 `/api/voice/start`） |
| `image`、`video` | ComfyUI 或雲端生成 | 依工作流程設定。`image` 可帶 `chainVideo: true`（完成後接著生影片）與 `chainUpscale: true`（先用 ComfyUI 放大範本放大，放大後的圖片成為鏡頭圖片再生影片，只在 `chainVideo` 時有效） |
| `upscale`、`upscalevideo` | 放大 | 需要 video2x |
| `kenburns` | 圖片推拉（ffmpeg zoompan，緩入緩出，長度預設為鏡頭長度，完成後換上新影片版本） | `{"preset", "duration", "source"}`：`preset` 是 `zoom_in`、`zoom_out`、`pan_left`、`pan_right`、`pan_up`、`pan_down`、`zoom_in_left`、`zoom_in_right`、`static`、`handheld` 或 `custom`（清單在 `/api/bootstrap` 的 `presets.kenburns`），`source` 不給時用鏡頭使用中的圖片。`custom` 另帶 `{"from": {"x", "y", "zoom"}, "to": {...}}`：`x`、`y` 是畫面中心在圖片上的位置（0 到 1），`zoom` 1 到 8（1 是整張圖）；缺的欄位用預設（起點 0.5、0.5、1，終點 0.5、0.5、1.18），超出範圍夾回，不是物件或數值格式不對時 400。畫面不會超出圖片，中心靠邊時停在邊緣。`handheld`（模擬手持）停在一個景別輕微晃動，另帶 `{"frame": {"x", "y", "zoom"}, "amount", "speed", "rotation", "seed"}`：`frame` 同 `custom` 的格式（預設 0.5、0.5、1），`amount` 晃動幅度是畫面寬度的百分比 0 到 5（預設 1），`speed` 0.1 到 4（預設 1，最慢的擺動約 5 秒一個來回），`rotation` 最多旋轉幾度 0 到 3（預設 0.3），`seed` 0 到 9999 的整數，不給時由鏡頭 id 決定；超出範圍夾回。晃動與旋轉需要的邊界自動放大補上，畫面不超出圖片；用 perspective 濾鏡在像素之間取樣，慢速晃動不會一格一格跳。版本的 `source` 與 `params` 記錄 `preset`，`custom` 另記 `from`、`to`，`handheld` 另記 `frame`、`amount`、`speed`、`rotation`、`seed` |
| `lastframe` | 擷取一格畫面成圖片 | `{"source", "target", "targetShot", "at"}`：`at` 是原始影片秒數（不給時取最後一格）；`target` 是 `next`（下一個鏡頭，預設）、`self`（本鏡頭）或 `shot`（`targetShot` 指定的鏡頭，定格用）。上方影片定格用 `{"overlay", "source", "t", "at"}`：`overlay` 是片段 id，`source` 是素材 id，`at` 是素材秒數，`t` 是時間軸秒數；完成時才套用定格，片段在這期間被刪掉、移走或後面沒有空位時工作失敗，專案不變 |
| `mcsync` | 對齊機位（3.7.3 節）：比對素材庫裡每支有聲音、10 秒以上、沒有防抖、沒丟進垃圾桶的影片（響度包絡互相關，不同攝影機兩兩比），把同時間錄的檔寫進 `sync`（一個復原步驟「對齊機位」）。攝影機代號從檔名取（`CAM_B_...` 是 B，`C1312` 是 C），少於兩台時回 400。聲音接得起來的檔算一組，每組以組裡已經有 `sync` 的檔為準（它不動），沒有時以最多鏡頭用的那台（主機位）為準，再排到已對齊的檔之後 10000 秒；跟其他檔都沒有重疊聲音的檔不寫。響度包絡存在 `media/cache/mcsync/` 重用 | `{}`，不需要 `shotId`；`result` 是 `{"message", "synced": 對上的檔數, "alone": 沒對上的檔數, "pairs": 比對成功的組數}`，`notes` 列出沒對上的檔名 |
| `camcolor` | 對齊主機位色調（3.8.2 節）：量測上層攝影機片段跟同一時刻主層鏡頭的色差，擬合色溫、色調，寫報告與比對圖，不改專案 | `{"overlays", "expand", "mask", "sat", "refitHand"}`，不需要 `shotId`；送出時 `overlays` 會換成實際要量的片段 id（依 `expand` 展開）。`result` 是 `{"message", "report": 工作 id, "clips", "checked", "skip", "set"}` |
| `reverse` | 產生倒放影片，完成後換上並鏡像修剪範圍 | `{"source": 版本 id}`，不給時用鏡頭使用中的影片 |
| `erase` | 擦除框逐格擦除（LaMa），完成後換上「擦除」版本 | `{"source": 版本 id, "from", "to"}`：原始影片的秒數範圍（夾在影片長度內，至少 0.1 秒），`source` 不給時用鏡頭使用中的影片，鏡頭要正在播這段影片；送出當下的擦除框與輸出尺寸記進工作。通常由剪輯指令 `erase` 送出。逐格擦除在另一個裝好 simple-lama-inpainting 與 CUDA 版 torch 的 Python 裡跑（`erase_worker.py`）：環境變數 `VC_LAMA_PYTHON` 指定，否則依序試 APP 自己的 Python、`py -0p` 列出的、PATH 上的 `python`，找到後記住；都不行時工作失敗，訊息列出試過哪些。做好的版本 `parent` 是原始影片，`source` 是 `{"backend": "local", "tool": "erase", "from", "start", "end", "boxes", "frame"}`：`start`、`end` 是在原始影片的範圍，`boxes` 是做的時候的擦除框（追蹤路徑換成版本的秒數），`frame` 是當時的 `[寬, 高, 縮放方式]`。工作期間鏡頭換了版本、修剪超出範圍、改了擦除框或輸出尺寸時，做好的只加進版本，不換上 |
| `p5render` | 用改過的文字重算 p5 動畫，完成後換上（4.1 節） | `{"media", "texts": [{"at", "text"}]}`，不需要 `shotId` |
| `namecard` | 人名字卡：用 Edge 或 Chrome 無頭模式開 `web/namecard.html?card=<JSON>&w=&h=` 畫成透明 WebM（VP9 alpha，專案尺寸與影格率），放進素材庫 | `{"card", "start"}` 加新字卡：放在 `start` 秒、最上層畫面軌（那段有片段時先 `layer.add` 一條新軌），一個復原步驟「加入人名字卡」。`{"card", "media"}` 重畫：素材要有 `namecard`，重新連結檔案並更新 `namecard` 與名稱，`in` 為 0 且長度等於舊長度的片段改成新長度，一個復原步驟「修改人名字卡」。`card` 是 `{"unit", "name", "title", "unitFill", "unitInk", "nameFill", "nameInk", "strip", "len"}`：文字上限 60、30、30 字，`name` 必填，顏色 `#RRGGBB`，`len` 1 到 30 秒；格式不對 400，重畫的素材不存在 404，找不到瀏覽器或 ffmpeg 沒有 libvpx-vp9 時 503。素材的 `namecard` 也能用 `media.update` 改（同樣檢查），但只改資料不重畫 |

同時執行數量：ComfyUI 與語音轉字幕共用 1 個、雲端服務 2 個、ffmpeg 類 2 個、輸出 1 個、建立副本 1 個。

雲端生成：
- 供應商設定的 `price`（美元，0 表示不估算）是影片每秒或圖片每張的單價。有單價時工作的 `payload.cost` 是預估金額，`notes` 寫出預估費用，完成後記進本月累計（`GET /api/costs` 回 `{"month", "usd", "jobs", "byProvider"}`，`/api/bootstrap` 的 `costs` 與 SSE 的 `costs` 事件同一格式）。
- 雲端版本的 `source.requestKey` 是請求代號（供應商設定、提示詞、尺寸、種子、秒數、參考圖）。同一個專案再送出代號相同的請求時，複製那個版本的檔案成為新版本，不再呼叫雲端，`notes` 會註明。
- 影片比例和專案差超過 5% 時置中裁成專案比例（重新編碼，原檔不保留），`notes` 會註明原本的比例。
- 偵測模型（`POST /api/providers/{id}/models`）的影片欄位多帶 `durations`（每個模型可用的秒數）與 `ratios`（fal.ai 模型可用的比例）。Replicate 需要 Token；可靈、Runway、MiniMax、Stability 讀 GitHub 上 main 分支的 `app/vc/providers/model_lists.json`，讀不到時用內建清單，`message` 會說明。

風格庫（所有專案共用，存在 `data/style-library.json`）：`GET /api/styles` 回 `{"styles"}`，新的在前；`POST /api/styles {"name", "prompt", "negative", "pid", "item"}` 新增一筆，`pid` 與 `item`（版本或素材 id）選填，給了就複製那張圖當樣張，回 `{"style", "styles"}`；`DELETE /api/styles/{id}` 刪除；`GET /api/styles/{id}/picture` 取樣張（沒有時 404）。樣張只是外觀參考，生成時不會送出。

## 6. 語音轉字幕

```python
job = vc.job("transcribe", pid, shot_id)
vc.wait(job["id"])
```

- 辨識該鏡頭修剪範圍內的原聲，字幕直接加在鏡頭在時間軸上的位置。鏡頭必須在序列裡、影片要有聲音。
- 已有字幕時新字幕會另外加入，不會取代。整批可用一次 undo 收回。
- 引擎是另一個專案 Speech-to-subtitle（faster-whisper large-v3，選用 MFA 精準對齊）。設定在 `settings.stt`：`{"folder": "", "python": ""}`。留白時找 VC 同一層的 `Speech-to-subtitle` 資料夾，Python 用它 `pyvenv.cfg` 指向的直譯器。
- 自我檢查：`POST /api/stt/check`（最多 180 秒），回 `{"ok", "cuda", "model", "ffmpeg", "mfa", "opencc", "folder", "python"}`，`ok` 由 worker 判定（Speech-to-subtitle 有 CPU 模式時只看模型；沒有 CUDA 時 `cuda.ok` 為 false、`device` 為 `cpu`）。
- 取得 SRT：`GET /api/projects/{pid}/captions.srt`（UTF-8 含 BOM；不含標題字卡與停用的字幕；沒有字幕時 409）。不加參數時，全部字幕依時間排成一份。加 `?track=main` 只取主字幕軌，加 `?track=<字幕軌 id>` 只取那一軌（例如雙語匯入後分別取中文、英文 SRT）；軌道不存在時 404。
- 存到輸出資料夾：`POST /api/projects/{pid}/save-srt`，本文 `{"track": ""}`（可省略，規則同上）。內容和 `GET` 相同，存成專案輸出資料夾（`settings.exportFolder`，沒有時是共用匯出資料夾）裡的 `<專案>_<日期時間>.srt`（同名時加 `-2`、`-3`，不覆蓋），記進專案的輸出成品（`GET /exports` 的 `kind` 是 `captions`）；回 `{"name", "path", "folder"}`，`path` 可直接給 `/reveal`。APP 的「只輸出 SRT」與「輸出成品 › 字幕檔 SRT」用這個。
- 匯入 SRT：`POST /api/projects/{pid}/captions.srt`，body 是 .srt 檔原始內容（最多 10 MB），回 `{"rev", "added", "voiced"}`。字幕放在檔案記載的時間（序列秒數）加上 `?offset=` 秒數（預設 0），位置 `bottom`、不綁鏡頭；`<...>` 與 `{\...}` 標記會拿掉，多行文字保留換行（每行去頭尾空白、略過空行），超過 500 字截斷。編碼依序判斷：有 BOM 的 UTF-16、UTF-8（BOM 可有可無）、其餘當 Big5。加 `?replace=1` 先刪掉專案現有字幕（標題字卡保留），這時 `?voices=` 決定綁在舊字幕上的配音：`delete`（預設，刪掉）、`keep`（留在配音軌當一般片段）、`regen`（刪掉，新字幕沿用時間重疊最多的舊字幕的說話者，方便重新配音）；`voiced` 是有說話者的新字幕 id。整批是一個 undo 步驟（標籤「匯入 SRT」）。檔案裡沒有可用字幕時回 400 且不動現有字幕。

### 6.1 匯入中英對照文字（雙語字幕）

```python
text = vc.docx_text("對照.docx")  # POST /api/script/docx：Word 檔先轉成文字；純文字可直接送
out = vc.bilingual(pid, text, english="single", align=True)  # POST /api/projects/{pid}/captions/bilingual
vc.wait(out["job"]["id"])                                     # align: true 時接著跑語音對齊
```

`POST /api/projects/{pid}/captions/bilingual`，本文：

| 欄位 | 預設 | 說明 |
|---|---|---|
| `text` | 必填 | 中英對照文字（30 萬字、3000 組以內），一行中文接一行英文，或一行英文接一行中文 |
| `english` | `double` | 英文字幕的行數：`double` 一句最多兩行，`single` 一行（太長的句子切成更多段）。其他值 400 |
| `start` | `0` | 第一句的開始秒數（序列秒數） |
| `replace` | `false` | 先刪掉「中文」「English」兩軌原有的字幕與綁在上面的配音，再加入 |
| `dryRun` | `false` | 只回傳會加入什麼，不修改專案 |
| `align` | `false` | 加入後接著送出 `align` 工作，對齊中文軌（英文跟著中文） |

規則：

- 配對：文件第一行是哪種語言，就以那種語言的每一行開始一組；另一種語言的下一行配進這一組，連續兩行同語言（翻譯分成兩段）時接在一起。漢字佔字母數五分之一以上的行算中文。行首的項目符號（`*`、`•`、`-` 等）會拿掉。
- 軌道與樣式：中文放「中文」軌、套「雙語中」樣式，英文放它下面的「English」軌、套「English」樣式，兩者都在畫面下方，英文在最下一行。專案還沒有這兩條軌道或這兩個樣式時自動建立，已有同名的就沿用（使用者改過的樣式照改過的用）。
- 切段：一組超過畫面寬度時，在標點處切成幾段（中文一行、英文依 `english` 一或兩行，中英切成相同段數，最多 8 段）；書名號、引號、括號裡的文字與數字前面盡量不切。
- 時間：未對齊前依閱讀速度一句接一句排（中文約每秒 4 字、英文每秒 2.5 字，每句 1.2~8 秒）。每句英文的 `pair` 指向同一段的中文。
- 整批是一個 undo 步驟（標籤「匯入雙語字幕」）。

回應：

```json
{"pairs": 177, "count": 196, "notes": ["38 段超出畫面寬度，已切成較短的字幕"],
 "tracks": {"zh": "ct_...", "en": "ct_..."},
 "segments": [{"zh": "歡迎收看本週的旅遊特輯", "en": "Welcome to this week's travel special",
               "split": false, "start": 0.0, "end": 3.25}],
 "rev": 41, "job": {"id": "j_...", "kind": "align", ...}}
```

`segments` 最多回 300 段（`count` 是全部段數）。`dryRun` 時沒有 `rev`、`job`。`align: true` 但對齊工作無法開始時（例如時間軸沒有片段、Speech-to-subtitle 不在），字幕照樣加入，回應改帶 `alignError`（原因）而沒有 `job`。

注意：`/api/script/docx` 遇到有表格的 Word 檔時只回表格內容（tab 分隔），左右兩欄排版的中英對照不適用，請改成上下交錯的段落再匯入。

### 6.2 語音對齊字幕

`POST /api/projects/{pid}/captions/align {"track": "main" 或字幕軌 id}` → `{"job": {...}}`（等同 `POST /api/jobs {"kind": "align", "pid", "payload": {"track"}}`）。

- 把時間軸目前的聲音（和輸出相同的混音，不含淡入淡出）轉成 16 kHz 單聲道交給 Speech-to-subtitle 辨識一次，拿到每個字的時間，再把這一軌的字幕文字和辨識結果逐字比對（中文一個字、英文一個詞算一個單位，不分大小寫、全半形、標點）。
- 一句字幕至少 30% 的字對得上（連續兩個字以上才算；三個字以內的短句可以單字對上），就移到那段語音的時間，開頭或結尾聽錯的字依語速往外補；字幕之間不到 0.5 秒的停頓會補滿，避免字幕閃爍。
- 對不上的句子維持原本長度，排進前後兩句對上的字幕之間的空檔（空檔太短時等比例縮短），並設成 `disabled: true`，等人檢查。最後一句對上的字幕之後的句子排到時間軸結尾為止，放不下時同樣等比例縮短（每句至少 0.2 秒，句數太多時才會超出結尾）。對上的句子 `disabled` 設回 `false`。
- `pair` 連在一起的字幕（雙語匯入的英文）跟著同時移動；綁在字幕上的配音（`captionId`）跟著平移，`fixed` 的不動。標題字卡不參與對齊。
- 只用來移動既有字幕，不新增字幕（要從聲音產生新字幕請用 `transcribe`）。
- 結果寫成一個 undo 步驟（標籤「語音對齊字幕」）；工作的 `result` 是 `{"message", "heard", "unheard"}`。聲音裡完全辨識不到語音時不修改字幕，`message` 會說明。
- 送出時檢查：軌道不存在 404；軌道上沒有可對齊的字幕、時間軸上沒有片段、Speech-to-subtitle 找不到時 400。和 ComfyUI、語音轉字幕共用同一個執行位置。
- 限制：比對依時間先後進行，影片內容的順序和字幕順序不同（段落對調、整段重複）時，那幾段會對錯或對不上。

### 6.3 歌詞對齊（KTV）

`POST /api/projects/{pid}/captions/lyrics {"text": 歌詞, "language": "zh"}` → `{"job": {...}}`（等同 `POST /api/jobs {"kind": "lyrics", "pid", "payload": {"text", "language"}}`）。

- `text`：一行一句，空行、段落標記（整行是 `[Verse 1]`、`【副歌】`、`［間奏］` 這類括號）與行首是 `#`（或全形 `＃`）的說明行略過，行內連續空白合成一個。格式範例檔在 `GET /assets/lyrics-template.txt`（AI 助理面板與專案文件清單都有下載按鈕），給模型或使用者照著填。上限 20000 字、300 句、每句 60 字。`language` 是 Whisper 語言代碼，不給時依文字猜：有假名 `ja`、有韓文 `ko`、有漢字 `zh`，其他 `en`。
- 把時間軸目前的聲音（和輸出相同的混音）轉成 16 kHz 單聲道，用 Speech-to-subtitle 的 Python 執行 stable-ts（模型 `medium`，需要 NVIDIA GPU）把已知歌詞對到歌聲，拿到每個字的時間。
- 每句歌詞成為一句字幕，`kt` 是每個字開始刷色的時間（2 節 `captions`）。奇數句放「歌詞上」軌、樣式「KTV 上行（置左）」，偶數句放「歌詞下」軌、樣式「KTV 下行（置右）」；軌道、樣式沒有時新增，有同名的就沿用。這兩軌原有的字幕先刪掉（綁在上面的配音一起移除），所以重跑會整批取代。
- 換頁時間依參考 KTV 影片量測：一段（歌曲開頭，或停唱超過 6 秒後的第一句）的前兩句在第一句開唱前 3 秒出現；唱完的句子保留到同一列的下一句接手（上列在下一句開唱前 1.2 秒換，下列在中間那句上列開唱前 0.2 秒換），每句唱完至少留 0.3 秒；一段最後兩句在最後一個字唱完後 2 秒消失。
- 模型聽不出位置的句子（被壓到幾乎沒有時間）排在前後聽得出的句子之間的空檔，設成 `disabled: true` 等人檢查；離同句其他字太遠的字拉回旁邊、被壓成零秒的字分到時間，這些句子算「修正過」。
- 結果寫成一個 undo 步驟（標籤「歌詞對齊」）；工作的 `result` 是 `{"message", "lines", "unheard", "repaired"}`，`unheard`、`repaired` 是句子編號（從 1 起算）。整首都聽不出歌詞時 422，不修改專案。
- 送出時檢查：沒有歌詞、只有段落標記、超過上限 400（太長 413）；時間軸上沒有畫面，或歌曲比畫面長超過 0.5 秒 400（聲音只混到畫面結束，請先拉長背景圖）；Speech-to-subtitle 找不到 400。和 ComfyUI、語音轉字幕共用同一個執行位置。
- 需要：Speech-to-subtitle 的 Python 裝了 stable-ts（`pip install stable-ts`），第一次執行會下載約 1.5 GB 的 `medium` 模型。
- 對齊後可在時間軸上拖曳每句字幕的關鍵幀調整刷字速度，或直接改字（關鍵幀跟著字走，2 節）。

## 7. 輸出

```python
path = vc.export(pid, quality="high", burnCaptions=False)
```

`POST /api/jobs` 的 `{"kind": "export", "pid": pid, "payload": {"options": {...}}}`，options：

| 欄位 | 值 |
|---|---|
| `quality` | `high`、`standard`、`compact`、`draft`。`compact` 是 Main profile、AAC 160k（x264 CRF 22 preset fast，NVENC cq 26 preset p5，兩者檔案大小相近），檔案小、適合上傳 |
| `encoder` | `auto`、`libx264`、`h264_nvenc`、`h264_amf`、`h264_qsv` |
| `burnCaptions` | 字幕燒進畫面（沒給時用設定，預設開） |
| `captionSize` | 沒有套用字幕樣式的字幕大小 16~160 px；沒給時用設定的「內建字幕大小」，和預覽畫面相同（預設 52） |
| `fadeIn`、`fadeOut` | 開頭淡入、結尾淡出秒數 |
| `clipAudio` | 保留影片片段本身的聲音 |
| `fit` | 畫面比例不同時 `contain`（完整顯示）或 `cover`（填滿） |
| `format` | `mp4`（預設）；`wav`（16-bit PCM）或 `mp3`（320k）只輸出混音後的聲音，不算畫面 |
| `size` | 輸出尺寸 `[寬, 高]`（16~7680，自動取偶數）。和專案比例差 1% 以內時整段直接用這個尺寸合成（放大過的素材不會先縮回專案尺寸）；比例不同時合成完再縮放，依 `fit` 加黑邊或裁切。省略或 `null` 用專案尺寸 |
| `maxrate` | 影片位元率上限（kbps，0 為不限）。x264 與 NVENC 在上限內維持畫質目標；AMF 與 Quick Sync 改用這個位元率的 VBR |
| `loudness` | 響度標準化目標 `-14` 或 `-16`（LUFS），`null`（預設）不調整。先量整段混音，再用單一增益調整，峰值不超過 -1 dBTP；其他值回 400 |
| `segmented` | 分段平行輸出（沒給時用設定 `export.segmented`，預設 `true`）。`mp4` 且序列 120 秒以上時，在片段起點切成每段至少 30 秒的幾段（最多 2 × 同時處理數，同時處理數 = CPU 邏輯核心數 ÷ 4，限 2~4），每段各用一個 ffmpeg 只開啟該段用到的素材、輸出 MPEG-TS，聲音另外混成一個 WAV，最後 concat `-c:v copy` 接起來、聲音編成 AAC；畫面和整支一次輸出逐格相同（vc/segments.py）。找不到切點時整支一次輸出；接合失敗時自動改成整支一次輸出 |

payload 加 `"srt": true`（和 `options` 同層，`format` 只能是 `mp4`，其他回 400）時，影片完成後在旁邊寫入同名的 `<影片名>.srt`（全部字幕，內容同 `GET captions.srt`，用輸出當下的專案內容），一起列在輸出成品，`notes` 寫出檔名；專案沒有字幕或寫入失敗只在 `notes` 註明，影片照樣完成。

輸出視窗的平台預設組（YouTube、Shorts、Reels、LINE）就是換算成 `size` 與 `maxrate`，選擇記在設定 `export.preset`（`""`、`youtube`、`shorts`、`reels`、`line`）。沒選平台時的「輸出尺寸」記在 `export.resolution`：`""`（專案尺寸）、`1080`、`2160`（短邊像素，和專案同比例）。

客戶審稿包：payload 加 `"review": true`（`format` 只能是 `mp4`，其他回 400）。影片輸出到專案輸出資料夾裡的新資料夾 `<專案>_審稿_<日期時間>`，旁邊寫入審稿網頁 `審稿.html`（vc/review_pack.py，頁面本身在 `app/vc/review_kit/`），輸出當下的鏡頭表存在專案的 `reviews/<id>.json`，回傳的修改意見靠它對回鏡頭。payload 加 `"musicSwap": true` 時（預設 false），審稿頁才顯示「更換配樂」（頁面 meta 的 `musicSwap`）；這時專案有背景音樂（`review_pack.music_clips`：有標背景音樂的軌只算那幾軌，沒標就算旁白、說話軌與分離原聲以外的音訊）的話，另外輸出拿掉這些片段的 `<影片名>_無配樂.mp3`（不做響度標準化），審稿頁試聽客戶的新配樂時播它；這一步失敗只在 `notes` 註明，審稿包照樣完成。完成時 `result` 多一個 `review: {"id", "folder", "page"}`。

首頁的「批次輸出」就是對每個勾選的專案各送一個 `export` 工作（`POST /api/jobs/batch`），輸出通道一次跑一個；每支影片存到自己專案的輸出資料夾。

輸出前可先 `GET /api/projects/{pid}/export-check`，回傳 `{"duration", "empty", "missing", "disabled", "missingAudio", "missingOverlays", "audioPastEnd", "captionsPastEnd", "videoHidden", "eraseStale", "glossary", "flashes"}`：`empty`、`missing`、`disabled` 是鏡頭清單的編號（沒有畫面、檔案不見、停用；隱藏畫面或整段被滿版上層片段蓋住的鏡頭看不到文字卡，不列入 `empty`、`missing`），`missingAudio`、`missingOverlays` 是不見的檔名，`...PastEnd` 是超出影片結尾、會被切掉的數量。`glossary` 是字幕疑似錯字 `[{caption, term, fix}]`（顯示中的字幕，依設定的字幕用語表；沒有詞庫時是空陣列）。`eraseStale` 是擦除框還沒擦除（沒按過「擦除」，或擦除後改過框、輸出尺寸）的鏡頭編號，停用與看不到的鏡頭不列；輸出時這些擦除框不處理。`flashes` 是閃幀：畫面切換處只出現 0.25 秒以內的別的畫面，依輸出的影格逐格判斷看得到的是哪個畫面（蓋滿畫面且不透明的最上層上層片段，否則畫面軌的鏡頭；同一個檔連續播的片段算同一段，整條時間軸只有一段時不列），格式 `[{key, start, end, frames, kind, label, layer | shot, before, after, ignored}]`：`start`、`end` 是第一格與最後一格之後那格的時間，`kind` 是 `shot`、`overlay` 或 `black`，`before`、`after` 是前後畫面 `{kind, label, layer | shot}`（開頭、結尾為 `null`），`ignored` 是 `key` 在專案 `flashIgnored` 裡（使用者按了略過；`key` 由前、本身、後三段畫面組成，片段移動後前後畫面一樣就仍算略過）。只列出問題，不會擋下輸出。

分段快取：分段輸出的每一段存在專案的 `media/cache/segments/<key>.ts`。`key` 是 `vc.BUILD`、ffmpeg 版本、該段的影格範圍、濾鏡圖（這次輸出的字幕檔與 LUT 檔名換成內容的 SHA-1）、編碼參數、每個輸入檔的路徑、大小與修改時間的 SHA-1 前 24 碼；同一個 key 已有檔案就直接沿用（更新修改時間），不重新輸出。每段燒的字幕只含該段前後 1 秒內的事件，所以改一句字幕只影響顯示它的段。混好的聲音存成同一資料夾的 `<key>.wav`（pcm_f32le、48 kHz 雙聲道，每分鐘約 23 MB；有響度時是套完第二階段的結果），響度量測報告存成同名 `.json`（沒有響度時是 `null`）；這個 `key` 用同樣的算法，但濾鏡圖換成純聲音的 `plan_audio_export`（影格範圍為 `null`），編碼參數換成 `["sound", 響度設定, 序列秒數]`，所以只要聲音片段、音量、響度、聲音素材檔都沒變就不重新混音。輸出結束時保留這次用到的段與聲音，其他 `.ts`、`.wav` 依修改時間從新到舊保留到總大小等於這次用到的，其餘刪除（刪 `.wav` 時一併刪同名 `.json`）。`GET /api/projects/{pid}/usage` 與 `POST .../purge` 不含這個資料夾。app.log 記「分段快取：N 段沿用上次輸出、M 段重新輸出」與「混音快取：沿用上次輸出」或「混音快取：重新混音」。

有指定 `loudness` 時，工作的 `notes` 會寫出調整前後的響度（例如「響度從 -20.3 調整到 -14 LUFS」），峰值太高、loudnorm 改用壓縮時另外註明；混音幾乎無聲（低於 -70 LUFS）時不調整。

完成後 `job["result"]["file"]` 是輸出檔的完整路徑，位在專案的輸出資料夾：專案設定 `settings.exportFolder`（`project.update` `{"patch": {"settings": {"exportFolder": "D:\\港口短片"}}}`）有填時存到那裡，沒填時存到共用匯出資料夾，設定 `export.folder`（`PUT /api/settings {"export": {"folder": "D:\\影片輸出"}}`），留白時是 `data/exports/`。影片、音訊與打包 ZIP 都照這個規則。資料夾在排入佇列時決定，寫進工作的 `payload.folder`（`export` 與 `package` 都有），之後改專案或共用設定只影響新排入的工作，所以不同專案排在同一個佇列也會各自存到自己的資料夾；舊版排入、沒有 `payload.folder` 的工作在執行時才看專案目前的設定。改用共用資料夾前輸出的舊檔留在專案資料夾，`file` 是相對路徑 `exports/...mp4`；`Path(專案資料夾) / file` 兩種都能用，專案資料夾在 `data/projects/<pid>/`。也可用 `GET /api/projects/{pid}/exports` 列出輸出檔。

### 7.1 素材夾（materials）

專案的 `settings.materialFolder` 記錄這支影片的腳本、工具、算圖結果放在電腦上的哪個資料夾。用程式建立專案時就填好，之後打包可以一起放進 ZIP，微調時也找得到原本的檔案。

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/projects/{pid}/materials` | 目前的素材夾 `{"folder", "exists", "files", "bytes", "skipped", "skippedCount", "inProject"}`：`folder` 沒設定時是 `""`；`files`、`bytes` 是打包時會放進去的檔案數與位元組；`skipped` 是略過的項目，`skippedCount` 是總數；`inProject` 為 true 時素材夾在專案資料夾裡（匯入備份還原的） |
| POST | `/api/projects/{pid}/materials` | 設定素材夾 `{"folder": 完整路徑, "create": true}`，回傳同 GET。`create` 預設 true，資料夾不存在時建立；false 時只記路徑。`folder` 給 `""` 清除設定（不刪檔案）。不列入復原步驟。相對路徑、整顆磁碟、包含專案資料夾的路徑回 400 |

用戶端：`vc.create_project(名稱, 寬, 高, 影格率, materials=路徑)`、`vc.materials(pid)`、`vc.set_materials(pid, 路徑)`。

打包：`package` 工作的 payload 加 `"includeMaterials": true`，素材夾放進 ZIP 的 `materials/`，manifest.json 的 `materials` 是 `{"dir", "from": 原路徑, "files", "bytes"}`（沒放時是 null）。設定的資料夾找不到時回 409；沒有設定素材夾時照常打包，工作備註會註明。

- 略過：`node_modules`、`venv`、`__pycache__`、`.` 開頭的檔案與資料夾、`.part`、VC 打包的 `*_package.zip`（含 `-N`）、連結資料夾。使用中讀不到的檔案跳過並寫進工作備註。
- `fullBackup` 時，p5 頁面在素材夾裡的不再另外放 `p5src/`。

匯入（`/api/projects/import`、`import-file`）一律把素材夾還原到新專案的 `data/projects/<pid>/materials/`，不寫回原路徑。回傳的 `materials` 是 `{"files", "kept", "copy"}`：`copy` 是還原的位置；`kept` 為 true 表示原路徑在這台電腦還在，`materialFolder` 不變；false 表示已改指到 `copy`。磁碟空間不足回 409。

## 8. 即時事件（SSE）

`GET /api/events`，每則格式 `data: {"type": "...", "data": {...}}`。第一則是 `hello`（`{"instance", "version", "build", "data"}`；重新連線後 `build` 和先前不同，代表 VC 已換成新版，介面會提示重新整理；`data` 是目前的資料位置，和先前不同時專案全部換過，介面會自動重新載入），緩衝溢位時送 `resync`（重新抓全部狀態），閒置時送 `: ping` 註解行。

type：`system`、`deps`、`comfy`、`workflows`、`queue`、`job`、`jobs`、`notify`、`settings`、`project`、`projects`、`costs`、`chat`、`voice-clean`。

`chat` 是 AI 助理（第 11 節）的進度：每執行一個工具送一則 `{"pid", "id", "step"}`，這一輪結束（不論成功、失敗或停止）送 `{"pid", "id", "done": true}`。

`voice-clean` 是 `POST /api/projects/{pid}/voice-clean` 處理中的進度：大約每 0.25 秒送一則 `{"pid", "id", "progress"}`（`id` 是音訊片段或鏡頭，`progress` 0~1，最多 3 位小數）。已有處理檔、直接回應時不送；同一片段有新的請求後，舊的不再送。處理完沒有結束事件，以請求的回應為準。

## 9. 端點總表

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/ping` | 健康檢查 |
| GET | `/api/bootstrap` | 介面啟動所需的全部狀態 |
| GET | `/api/events` | SSE 事件串流 |
| GET | `/api/system` | 系統資訊，含記錄檔總大小 `logBytes`、目前的資料位置 `dataDir` 與 `dataLocation`（1.4 節） |
| GET、POST | `/api/system/data-location` | 查看或切換資料位置（1.4 節）；`/check` 先查看一個資料夾、`/forget` 從用過的清單移除 |
| GET | `/api/system/fonts` | 可用字型 |
| GET | `/api/title-templates` | 標題範本：`{templates: [{id, name, hint, len, fields: [{key, label, text, color, boxColor}]}]}`，`boxColor` 為 `null` 表示該欄位沒有底色 |
| POST | `/api/system/ffmpeg` | 重新偵測 ffmpeg |
| POST | `/api/system/reveal` | 在檔案總管開啟資料夾 `{"what": ...}`：`data`、`logs`、`workflows`、`projects`（所有專案）、`materials`（要加 `"project": pid`，開這個專案的素材夾，沒設定或找不到時 404）、`exports`（共用匯出資料夾；加 `"project": pid` 時開這個專案的輸出資料夾，專案沒有另外指定時仍是共用的，專案不存在 404）。檔案總管視窗會移到最上層（已開著的資料夾約 1 秒後） |
| GET | `/api/system/deps` | 相依套件狀態 `{"items": [{id, required, ready, path, version, installedVersion, latest, update, task}]}`：`installedVersion` 只有用的是 `data/tools` 裡 APP 裝的那份才有值（否則 `null`），`latest` 是目前清單上的版本，`update` 為真代表可以更新 |
| POST | `/api/system/deps/check` | 讀 GitHub 儲存庫上的 `app/vc/deps.json`，版本較新的元件換成新清單；回傳同上，另加 `remark`（取不到或格式不對時的說明，正常時空字串） |
| POST | `/api/system/deps/install` | 安裝或更新相依套件 `{"id": ...}`；下載中斷時保留已下載的部分，下次從斷點接著下載，來源失敗時換下一個 |
| GET | `/api/system/release` | 比對 GitHub 上最新 Release `{"current", "latest", "newer", "url", "published", "remark", "prompt"}`；結果保留 6 小時。`prompt` 是有新版時貼給 Claude 的更新步驟（帶入版本、程式與資料資料夾、安裝方式：執行檔、git 或原始碼），沒有新版時空字串 |
| POST | `/api/system/release/check` | 同上，但不用保留的結果，重新查一次 |
| GET | `/api/system/help` | 使用說明 `docs/使用說明.md` 的內容 `{"markdown"}`，「說明」頁顯示的就是它；檔案不在時 404 |
| GET | `/api/system/debug-bundle?project=pid` | 除錯資料 ZIP：記錄檔、系統資訊、設定（ntfy 主題遮住）、金鑰只標示有沒有設定、工作清單；加 `project` 時附上該專案的 project.json（找不到 404） |
| POST | `/api/system/clear-logs` | 清除記錄檔（使用中的清空，其餘刪除），回 `{"freed", "system"}` |
| POST | `/api/system/client-error` | 頁面錯誤寫入 app.log `{"message", "stack", "view"}` |
| POST | `/api/system/pick-folder` | 開啟 Windows 選擇資料夾視窗，回 `{"path"}`（按取消時 `null`）；已有一個開著時 409，非 Windows 501 |
| POST | `/api/shutdown` | 關閉 VC |
| POST | `/api/tray` | 顯示系統托盤圖示，回傳 `{"tray": bool}`（從桌面啟動時由啟動程式呼叫） |
| GET／PUT | `/api/settings` | 設定。`notify.ntfy.when`：`all`（全部完成都通知）或 `failed`（只通知失敗）；`notify.exportSound`：`false` 時輸出（`export` 工作）成功不播放提示音、系統通知也不出聲，失敗照常（預設 `true`，`notify.sound` 關閉時不論這項都不出聲）；`history.keep`：每個專案保留幾份版本紀錄（5~500，預設 50）；`export.segmented`：分段平行輸出（預設 `true`，見輸出選項 `segmented`）；`glossary`：字幕用語表（最多 20000 字），一行一個正確寫法，可接「=錯字,錯字」，用在輸出前檢查（`glossary`）與 `glossaryFix` 指令，不影響輸出 |
| POST | `/api/settings/default-updates` | 回答「預設值已更新」提示：`{"apply": [項目, ...]}` 列出的換成新預設，其餘保留，回 `{"settings", "providers"}` |
| GET／PUT | `/api/secrets` | API 金鑰（只回是否已設定與遮罩後的值） |
| GET／POST | `/api/projects` | 專案列表／新增 `{"name", "settings", "starter"}` |
| POST | `/api/projects/import?name=x.zip` | 匯入打包的 ZIP（本文為檔案），回 `{"project", "fullBackup", "files", "dropped", "p5Moved", "materials"}`：一定新增專案；`p5Moved` 是原本的 p5 頁面在這台電腦找不到、改連到包內副本（`p5src/` 或 `materials/`）的影片數；`materials` 是素材夾的還原結果，包內沒有時是 null（7.1 節）；預覽檔（`preview2`、`preview4`、`previewAudio`、`previewAudioSpeeds`）不在包內，匯入時移除 |
| POST | `/api/projects/pick-zip` | 開啟 Windows 選檔視窗（從共用匯出資料夾開始）選專案 ZIP，回 `{"path"}`（取消時 `""`）；非 Windows 501 |
| POST | `/api/projects/import-file` | 匯入這台電腦上的 ZIP `{"path": 完整路徑}`，不另外複製上傳，原檔留在原處；回傳同 `/api/projects/import`。不是 .zip 時 415，相對路徑或找不到時 404 |
| GET／DELETE | `/api/projects/{pid}` | 讀取／移到垃圾桶（有工作時 409）。DELETE 加 `?exports=1` 一併刪掉輸出資料夾（共用或專案自己的）裡這個專案輸出的檔，回 `{"removedExports", "exportsInUse"}`（被其他程式開著刪不掉的檔數），這些檔無法從垃圾桶還原 |
| POST | `/api/projects/{pid}/open` | 設為最近開啟的專案 |
| POST | `/api/projects/{pid}/duplicate` | 複製專案 `{"name": "第一版交稿"}`（可省略，最多 120 字，預設原名加「（副本）」），回傳 `{"project": {...}}`，鏡頭與字幕代號和原專案相同，`folder` 與原專案相同；輸出檔、版本紀錄與快取不複製。加 `"background": true` 改排成 `duplicate` 工作（lane `local:copy`），立刻回傳 `{"job": {...}}`，進度是已複製的位元組比例，`payload.bytes` 是要複製的大小，完成後 `result.projectId` 是副本代號；磁碟剩餘空間不足（副本大小加 1 GB）時回 409 |
| POST | `/api/projects/{pid}/ops` | 修改（第 3 節） |
| GET | `/api/projects/{pid}/timeline` | 時間軸位置（3.7 節） |
| POST | `/api/projects/{pid}/edit` | 剪輯指令（3.7 節） |
| POST | `/api/projects/{pid}/analyze` | 量一格畫面，回建議的白平衡（3.8 節） |
| POST | `/api/projects/{pid}/auto-stabilize` | 量晃動，自動防抖（3.7.2 節） |
| POST | `/api/projects/{pid}/auto-color` | 自動白平衡與曝光（3.8 節） |
| POST | `/api/projects/{pid}/shots/{sid}/masks/{index}/track` | 遮罩追蹤移動（3.8.1 節） |
| GET | `/api/projects/{pid}/cam-color/{job}` | 對齊主機位色調的報告（3.8.2 節） |
| GET | `/api/projects/{pid}/cam-color/{job}/image?clip=` | 一段的比對圖（目前｜建議｜主機位） |
| POST | `/api/projects/{pid}/cam-color/{job}/apply` | 套用勾選片段的建議色調，一個復原步驟 |
| GET | `/api/projects/{pid}/mask-sticker` | 圖片或文字遮罩畫成的透明 PNG：query `mode`（`image`／`text`）、`media` 或 `text`、`font`、`color`、`w`、`h`（像素，1~4096）；沒有東西可顯示時 404 |
| POST | `/api/projects/{pid}/undo`、`/redo` | 復原、重做 |
| GET | `/api/projects/{pid}/history` | 版本紀錄 |
| POST | `/api/projects/{pid}/history/{rev}/restore` | 還原版本 |
| POST | `/api/projects/{pid}/upload` | 上傳檔案（第 4 節） |
| POST | `/api/projects/{pid}/pick-files` | 系統選檔視窗（第 4 節，只限 Windows） |
| POST | `/api/projects/{pid}/import-picked` | 匯入選檔視窗選到的檔案（第 4 節） |
| POST | `/api/projects/{pid}/borrow` | 貼上從另一個專案複製的片段前，把它用到的素材與 take 複製過來（第 4 節） |
| POST | `/api/projects/{pid}/soundvault` | SoundVault 的聲音放上時間軸並記錄用途（第 4 節） |
| GET | `/api/soundvault/assets` | 搜尋 SoundVault（第 4 節） |
| GET | `/api/soundvault/assets/{id}/file` | 播放 SoundVault 音檔（第 4 節） |
| GET | `/api/soundvault/health` | SoundVault 是否開著（第 4 節） |
| POST | `/api/soundvault/test` | 測試某個 SoundVault 位址能不能連（第 4 節） |
| POST | `/api/projects/{pid}/preview-files` | 製作低解析度預覽檔 `{"scale": 2}`（2 或 4）：在背景轉檔還沒有預覽檔的影片（播放中的鏡頭版本與上層片段；`mediaIds` 可再指定素材 id 清單，最多 200 個，多機位面板用它要機位小畫面的 1/4 預覽檔），回 `{"pending": 還要製作的數量}`；每完成一支就寫進版本或素材的 `preview2`／`preview4`（專案變更事件） |
| POST | `/api/projects/{pid}/audio-files` | 製作預覽聲音檔：在背景把預覽會播放、還沒有聲音檔的影片與音訊轉成 WAV，回 `{"pending": 還要製作的數量}`；每完成一個就寫進版本或素材的 `previewAudio`（專案變更事件）。變速播放的片段另做該速度的檔，寫進 `previewAudioSpeeds`，同時移除已沒有片段使用的速度 |
| GET | `/api/projects/{pid}/media/{mid}/p5` | p5 動畫的文字與連結（4.1 節） |
| POST | `/api/projects/{pid}/media/{mid}/p5/link` | 連結或取消連結 p5 頁面（4.1 節） |
| POST | `/api/projects/{pid}/pick-p5-page` | 選 p5 頁面的系統選檔視窗（4.1 節，只限 Windows） |
| GET | `/api/projects/{pid}/file?path=...` | 讀取專案內的檔案；`path` 也可以是這個專案輸出到輸出資料夾（共用或專案自己的）的完整路徑。支援 Range；影音檔（`video/*`、`audio/*`）的開放式範圍 `bytes=N-` 每次最多回 1 MB（206，`Content-Range` 標出實際範圍），讓播放中的影片不占住瀏覽器對同一主機的 6 條連線；`bytes=a-b`、`bytes=-N`、下載（`download=1`）與其他檔案照請求的範圍回 |
| GET | `/api/projects/{pid}/exports` | 輸出檔列表：這個專案輸出到任何資料夾（共用或專案自己的，依 `exports/.index.json` 記錄）的檔案，加上專案資料夾的舊檔，`path` 可直接給 `file?path=` |
| DELETE | `/api/projects/{pid}/exports/{name}` | 刪除輸出檔（`name` 是檔名，只能刪這個專案輸出的檔） |
| GET | `/api/projects/{pid}/export-check` | 輸出前檢查（第 7 節） |
| GET | `/api/projects/{pid}/flash-frames` | 只算閃幀，回 `{"flashes"}`（格式同 `export-check`） |
| GET | `/api/projects/{pid}/captions.srt` | 字幕 SRT |
| POST | `/api/projects/{pid}/save-srt` | 字幕 SRT 存到專案的輸出資料夾 |
| POST | `/api/projects/{pid}/captions.srt` | 匯入 SRT 字幕（第 6 節） |
| POST | `/api/projects/{pid}/captions/bilingual` | 匯入中英對照文字成兩軌字幕（6.1 節） |
| POST | `/api/projects/{pid}/captions/align` | 語音對齊一條字幕軌（6.2 節） |
| POST | `/api/projects/{pid}/captions/lyrics` | 歌詞對齊成 KTV 字幕（6.3 節） |
| POST | `/api/projects/{pid}/voice-clean` | 音訊片段的降噪、去回音、指定聲道處理檔 `{"id"}`：沒有符合目前設定的檔就先處理完才回應，回 `{"stems": {file, from, to}}`，不需處理時 `null`。檔案是 48 kHz 16 位元 WAV，依序是原音、降噪後、再去回音後各一組聲道（指定聲道或混成單聲道時各 1 聲道，否則各 2），涵蓋片段前後各多 2 秒的原始檔（`from`、`to` 是原始檔秒數）。強度、Low／Mid／High、低頻衰減、厚度、明亮在播放時混合，改這些不用重新處理；處理中的進度送 SSE 的 `voice-clean` 事件；同一片段有新的請求時舊的回 499 |
| POST | `/api/projects/{pid}/voice-channels` | 音訊片段原始檔每條音訊串流、每個聲道在片段範圍內的音量 `{"id"}`，回 `{"streams": [{"stream", "channels": [{"peaks", "peakDb", "rmsDb"}]}]}`：`peaks` 是 200 格 0~100（對應 -60~0 dBFS），整段無聲的聲道 dB 為 `null`；同專案有新的請求時舊的回 499 |
| POST | `/api/projects/{pid}/noise-sample` | 在播放頭取降噪的雜訊樣本 `{"id", "at"}`（`at` 是原始檔秒數，要落在片段上），回 `{"sample": {from, to}}`：在播放頭前後 10 秒內找空檔，先找播放頭所在與之後的，沒有再找之前最近的；雜音大小取這 20 秒裡最安靜的 5%（10 ms 一格、5 格中位數），比它響 6 dB 以上的是聲音，低於 -90 dBFS 的數位靜音不算；空檔兩端離聲音留 0.02 秒，取最長 1 秒（播放頭在空檔裡時從播放頭開始，往後不夠往前補）；都找不到超過 0.25 秒的空檔回 400。不改專案，前端拿結果用 `ops` 寫入 `denoise.sample` |
| POST | `/api/projects/{pid}/chat` | AI 助理對話一輪（第 11 節），等模型做完才回應 |
| POST | `/api/projects/{pid}/chat/cancel` | 停止進行中的一輪 `{"id"}`，回 `{"stopped": bool}` |
| GET | `/api/projects/{pid}/docs` | 專案文件（第 11 節）`{"docs": [{name, kind, size, modified}], "folder"}`，`kind` 是 `text` 或 `image`，`modified` 是 epoch 秒，依檔名排序，最多 300 個 |
| POST | `/api/projects/{pid}/docs` | 上傳一份專案文件：body 是檔案原始內容，`?name=` 檔名（只取最後一段，`\/:*?"<>|` 換成 `_`），回 `{"doc"}`。同名時加上「 (2)」；單檔最多 100 MB（超過 413，不留檔）；不支援的類型 415 |
| POST | `/api/projects/{pid}/docs/delete` | 刪除一份 `{"name"}`，不在時 404，無法復原 |
| GET | `/api/projects/{pid}/docs/file` | 檔案本身 `?name=`（面板的縮圖用），不在時 404 |
| POST | `/api/projects/{pid}/docs/reveal` | 在檔案總管開啟 docs 資料夾 |
| GET | `/api/projects/{pid}/shots.csv` | 鏡頭清單 CSV |
| GET | `/api/projects/{pid}/storyboard` | 分鏡表 HTML |
| GET | `/api/projects/{pid}/review.html` | 客戶審稿網頁（SB-13）：序列中每個鏡頭的畫面（data: URI，單檔可離線開啟）、秒數、提示詞與字幕，以附件下載（檔名 `<專案>_審稿.html`）。客戶在頁面留言後下載 `{"vc": "review-comments", "version": 1, "project", "name", "by", "at", "note", "shots": [{"id", "no", "name", "text"}]}` 的 .json 檔 |
| POST | `/api/projects/{pid}/review` | 匯入審稿意見檔（body 是 .json 原始內容，最多 2 MB，可有 BOM）：鏡頭意見加到該鏡頭的 `review`，`note` 與已刪除鏡頭的意見加到專案的 `review`，整批一個 undo 步驟（標籤「匯入審稿意見：<留言者>」）。回 `{"rev", "by", "shots", "general", "missing", "duplicate"}`（`duplicate` 是留言者、時間、文字都相同而略過的則數）。不是意見檔、屬於別的專案、全部已匯入過或沒有任何意見時回 400 |
| GET | `/api/projects/{pid}/revisions` | 已載入的修改意見輪次（客戶從審稿包回傳的 ZIP），新的在前，不含意見內容：`{"rounds": [{"id", "review", "by", "at", "note", "loaded", "source", "count", "decided", "done", ...}]}`，`loaded` 是 epoch 秒。輪次存在專案的 `revisions/<rid>/`（`round.json` 加 `附件/`），建立副本時一起複製 |
| POST | `/api/projects/{pid}/revisions` | 載入客戶回傳的 ZIP（body 是 ZIP 原始內容，最多 4 GB，`?name=` 檔名，要是 .zip）。ZIP 裡要有審稿頁產生的 `修改意見.json`（`"vc": "review-comments"`），附件在 `附件/`；ZIP 檔名可以是 UTF-8 或 CP950。回 `{"round": {...}}`。屬於別的專案、同一份已載入過回 409 |
| POST | `/api/projects/{pid}/revisions/pick` | 用系統視窗選 ZIP 解開後的資料夾載入（只限 Windows，其他系統回 501），取消時回 `{"round": null}` |
| GET | `/api/projects/{pid}/revisions/{rid}` | 一輪的完整內容 `{"round": {..., "items": [...]}}`。每條意見 `{id, kind, text, t, frame, shot, no, shotName, offset, marks, decision, extra, status, result}`：`kind` 是 `general`（整體意見，`id` 為 `all`、`t` 為 `null`）、`note`（文字意見）、`insert`（插入素材，另有 `insert: {type, name, duration, file, size}`，`file` 為 `null` 時附件遺失）或 `music`（更換配樂，`id` 為 `music`、`t` 為 `null`，另有 `music: {name, file, size, volume}`，`volume` 是客戶在審稿頁設的 0~1，沒調時 `null`；`text` 是客戶的配樂說明）；`t` 是審稿影片秒數，`shot`、`offset` 是審稿當下的鏡頭與鏡頭內秒數；`marks` 是 `{type: "rect", x, y, w, h}`、`{type: "arrow", x1, y1, x2, y2}`、`{type: "text", x, y, text}`，座標是畫面寬高的比例 0~1；`decision` 是 `agree`、`tweak`、`skip` 或 `null`；`status` 是 `pending`、`done`、`manual`、`failed` |
| DELETE | `/api/projects/{pid}/revisions/{rid}` | 移除這一輪（連同附件），不影響已套用的修改 |
| GET | `/api/projects/{pid}/revisions/{rid}/video` | 這一輪對應的審稿影片（支援 Range）；審稿包被移動或刪除時 404 |
| GET | `/api/projects/{pid}/revisions/{rid}/file` | 一個附件，`?path=附件/<檔名>` |
| PATCH | `/api/projects/{pid}/revisions/{rid}/items/{cid}` | 記錄決定 `{"decision"?, "extra"?}`（`extra` 是微調的補充指示，最多 4000 字），回 `{"item"}`。已套用的回 409；附件遺失的插入或配樂意見不能選 `agree`、`tweak` |
| POST | `/api/projects/{pid}/revisions/{rid}/items/{cid}/apply` | 套用一條已選 `agree` 或 `tweak` 的意見，回 `{"item"}`（`status`、`result`、`applied`）。插入素材：在那一格切開鏡頭、插入空白鏡頭（`shotId`），附件複製進專案後送 `ingest` 工作（`job`），整段一個 undo 步驟；鏡頭審稿後被刪除或移出序列時 `status` 為 `manual`。更換配樂：配樂檔直接放進專案（不送工作），刪掉 `music_clips` 找到的片段，新片段從 0 秒放在第一段原配樂的軌上，音量用 `music.volume`（`null` 時沿用原配樂），比影片長時截斷並加 `fadeOut`（2 秒，影片短於 4 秒時為片長一半），整段一個 undo 步驟；`extra` 不使用（介面只給同意或不採用）。文字意見：意見整句是「改成「X」」這類改字（`revisions.replacement`；`tweak` 時看 `extra`）、只有一個 `rect`、沒有 `text` 標註、紅框剛好蓋到一句字幕的連續幾個字（`captions.char_boxes` 照輸出排版算出每個字的位置）時不經 AI，直接 `caption.update` 換掉那幾個字，`steps` 為 0，undo 標籤「修改意見：字幕改字」；框起來的字已經是 X 時不改、`done`。其他交給 AI 助理（同 `/api/projects/{pid}/chat`，要先開啟文字模型），提示附上那一格的字幕（id、時間、文字）與每個紅框蓋到的字，請求會等到模型做完；助理回覆以「需人工處理」開頭或專案沒有變更時 `manual`，用完步驟上限或被停止時 `failed`，否則 `done`（`steps` 是助理呼叫工具的次數），`result` 後面加一行「實際變動：…」（比對套用前後的專案）。改字意見但 AI 動了字幕文字以外的東西、或沒改成 X 時 `manual`。`manual`、`failed` 時把助理這次留下的復原步驟從新到舊復原，`result` 後面註明「已復原」，最上面一步不是助理的（中途有人改了專案）就停下並註明沒能全部復原。`done` 時在意見的 `t`（更換配樂在 0 秒）加一個 `color: "green"` 的標記，`revision` 是 `"<rid>/<cid>"`，`name` 是「已修改：…」，`note` 寫客戶原話、`extra`（微調時）、修改內容與套用時間；改字、插入、配樂的標記和修改同一個 undo 步驟，AI 的另成一步「修改意見：加上修改標記」；整體意見不加。同一條已有標記時改用 `marker.update`。沒選同意或微調回 400，已套用回 409 |
| POST | `/api/projects/{pid}/revisions/{rid}/items/{cid}/reset` | 把 `done` 的意見改回 `pending`（清掉 `result`、`applied`、`steps`、`job`、`shotId`，`decision` 保留），回 `{"item"}`；不動專案內容與標記。不是 `done` 回 409 |
| POST | `/api/revision-report/inspect` | 修改分鏡表：`{"zip"}`（客戶回傳的 ZIP 路徑）回 `{"report": {"zip", "name", "by", "at", "video", "notes", "attachments", "found", "foundNote", "project"}}`。`found` 是要擷取畫面的審稿影片路徑，依序找審稿包原本的影片、同專案之後輸出且鏡頭與每段長度相同的審稿影片、ZIP 旁邊（或旁邊一層資料夾）同名的影片，都沒有時 `null`；`foundNote` 說明用了替代影片的原因；`project` 是 `{"id", "name"}`，找不到原專案時 `null`。不是 .zip 回 415，檔案不存在回 404 |
| POST | `/api/revision-report/pick` | 用系統視窗選 ZIP，回同 `inspect` 的 `{"report"}`，取消時 `{"report": null}`（只限 Windows，其他系統回 501） |
| POST | `/api/revision-report/pick-video` | `{"zip"?}`：用系統視窗選審稿影片（從 ZIP 所在資料夾開始），回 `{"video": {"path", "duration"}}`，取消時 `{"video": null}`（只限 Windows） |
| POST | `/api/revision-report` | `{"zip", "video"?}`：在 ZIP 旁邊建立 `<ZIP 檔名>_修改分鏡表/`（已存在時加 `-2`、`-3`），內含 `修改分鏡表.html`、`畫面/`（每則意見那一格、結束點、附件縮圖的 JPG）、`附件/`（ZIP 裡的附件原檔）。回 `{"folder", "page", "notes", "frames", "warnings"}`。`video` 指定時用它擷取畫面，長度與審稿包差超過 0.5 秒會加一條 `warnings`；沒有影片時用專案鏡頭縮圖，連專案都找不到時卡片沒有畫面、標註改寫成文字。選的檔案沒有影像回 400（不留下資料夾），`video` 不是影片副檔名回 415 |
| POST | `/api/revision-report/open` | `{"page", "reveal"?}`：用預設瀏覽器開修改分鏡表，`reveal: true` 時在檔案總管選取它。只接受檔名是 `修改分鏡表.html` 的檔案，其他回 404；只限 Windows |
| GET | `/api/projects/{pid}/materials` | 專案的素材夾：路徑、是否存在、檔案數、大小（7.1 節） |
| POST | `/api/projects/{pid}/materials` | 設定或清除素材夾 `{"folder", "create"?}`（7.1 節） |
| POST | `/api/projects/{pid}/reveal` | 在檔案總管開啟專案資料夾 |
| GET | `/api/projects/{pid}/usage` | 檔案使用量 `{"used", "unused", "orphans"}`（位元組；`orphans` 是沒用到的檔案相對路徑，含過期的暫存與中斷存檔留下的檔） |
| POST | `/api/projects/{pid}/purge` | 刪除 `orphans` 並清空復原堆疊，回 `{"freed"}` |
| POST | `/api/projects/{pid}/script/apply` | 套用劇本 |
| POST | `/api/script/parse`、`/api/script/docx` | 解析劇本文字、Word 檔（套用時產生的字幕 `shot` 就是它來自的鏡頭）。parse 收 `{"text", "mode", "detail"}`，回 `{"shots", "mode", "notes"}`；`detail: true` 時，劇本已寫好分鏡的段落（有標題列的分鏡表、編號動作）照原文切：每個動作一鏡，台詞放到說話者出現的鏡頭，備註欄的運鏡指示另成一鏡；其餘段落拆成 2 到 5 個不同景別的鏡頭；秒數依節奏與旁白長度安排，每個鏡頭多帶 `beat`（第幾段）與 `pace`（`slow`、`medium`、`fast`），套用時這兩欄不會存進鏡頭 |
| GET／DELETE | `/api/trash` | 垃圾桶列表／清空 |
| POST | `/api/trash/{folder}/restore` | 從垃圾桶還原 |
| | `/api/jobs...` | 背景工作（第 5 節） |
| POST | `/api/stt/check` | 語音轉字幕自我檢查 |
| | `/api/comfy...`、`/api/workflows...` | ComfyUI 伺服器與工作流程 |
| GET | `/api/workflows/comfyui.zip` | 所有工作流程範本（內建與自訂）轉成 ComfyUI 的 API 格式 .json，加上 `使用說明.txt`（每個範本需要的模型、放到哪個 `models` 子資料夾、範本有附的下載網址），以附件下載（檔名 `Video Console ComfyUI 工作流程.zip`）。.json 拖進 ComfyUI 畫面即可開啟；要輸入圖片的範本放一個 `LoadImage` 節點，預設值 `example.png` 當佔位 |
| GET | `/api/workflows/{wid}/comfyui.json` | 單一範本的 API 格式 .json，檔名取自範本名稱。找不到範本回 404 |
| | `/api/providers...`、`/api/llm/...` | 雲端生成服務、提示詞潤飾 |
| GET | `/api/costs` | 本月雲端預估費用（第 5 節） |
| | `/api/styles...` | 風格庫（第 5 節） |
| | `/api/voice/...` | 配音引擎 |
| POST | `/api/voice/start` | 在本機啟動 Audio8Voice（設定 `voice.folder`，空白時用 Video Console 旁邊的 `Audio8Voice` 資料夾），不等模型載入，回 `{"started"}`；已在執行或位址不是本機 18301 埠時回 `false`。`GET /api/voice/status` 多一個 `launchable`：能從本機啟動時為 true。生成配音時 Audio8Voice 沒開也會自動啟動，最多等 300 秒載入模型 |
| POST | `/api/notify/test` | 測試完成通知 |

## 10. 注意事項

- VC 會把專案存成 `data/projects/<pid>/project.json`（切換資料位置後在該位置的 `projects/`，見 1.4 節），請只透過 API 修改，不要直接改檔（伺服器有記憶體快取，直接改會被覆蓋）。每次修改先寫進同資料夾的 `project.journal`，停手 1 秒或連續修改每 10 秒才重寫 project.json，所以 APP 執行中直接讀 project.json 可能落後最多 10 秒，要最新內容請用 `GET /api/projects/{pid}`。
- 介面開著時程式也能同時操作，畫面會即時更新；使用者按 Ctrl+Z 會收回程式送出的修改。
- `/program.html` 是第二螢幕用的節目畫面，由剪輯頁的播放器開啟，透過瀏覽器的 BroadcastChannel `vc-program` 跟著主視窗播放，不出聲，也沒有自己的 API。
- 時間都用秒（浮點數）。鏡頭的 `trimIn`／`trimOut` 是原始影片的時間，字幕的 `start`／`end` 是序列上的時間，兩者不同。
- 長工作（ingest 4K 檔、transcribe、export）可能要數分鐘到數十分鐘，請用 `GET /api/jobs/{jid}` 輪詢或聽 SSE 的 `job` 事件。

## 11. AI 助理（文字模型對話）

剪輯頁的「AI 助理」面板（Ctrl+Shift+9）用的端點：使用者用一般的話交代，文字模型讀取專案、再透過和 HTTP API 相同的路由修改專案。Claude Code 這類外部程式直接呼叫前面幾節的 API 即可，不需要經過這裡。

需要先設定文字模型：`PUT /api/settings {"llm": {"enabled": true, "baseUrl": "http://主機:埠/v1", "model": "qwen3.6-35b-a3b", "temperature": 0.7}}`，金鑰（有的話）用 `PUT /api/secrets` 存成 `llm.api_key`。服務要相容 OpenAI 的 `/v1/chat/completions`，並支援 `tools`（function calling）。

```python
out = vc.post(f"/api/projects/{pid}/chat", {
    "messages": [{"role": "user", "content": "把附件匯入成中英雙語字幕，英文單行，再用語音對齊"}],
    "attachment": {"name": "對照.docx", "text": vc.docx_text("對照.docx")},
}, timeout=900)
print(out["reply"])
```

`POST /api/projects/{pid}/chat`，本文：

| 欄位 | 說明 |
|---|---|
| `id` | 這一輪的代號（英數、`_`、`-`，40 字內），停止時用；不給時自動產生 |
| `messages` | 對話紀錄 `[{"role": "user" 或 "assistant", "content"}]`，最後一則要是使用者的話。只取最後 20 則，每則前 4000 字 |
| `attachment` | 選填 `{"name", "text"}`：附加的文字（30 萬字內，Word 檔先用 `/api/script/docx` 轉文字）。模型會看到開頭 1500 字，`import_bilingual` 不給 `text` 時用整份附件 |
| `docs` | 選填，訊息裡 ＠ 提到的專案文件檔名（最多 8 個，見下方「專案文件」）。文字文件附上開頭 1500 字與總字數，其餘由模型用 `read_document` 分頁讀；圖片文件縮成 768 px 寬的 JPEG 當圖片附上。只提到一份文字文件且沒給 `attachment` 時，`import_bilingual` 不給 `text` 會用它 |
| `frames` | 選填，附上的預覽畫面 `[{"name", "url"}]`，最多 2 張，`url` 要是 `data:image/jpeg;base64,...`（每張 3 MB 內）。剪輯頁的相機按鈕送的就是這個 |

回應 `{"id", "reply", "steps", "stopped", "made"}`：

- `reply` 是模型最後的回覆。`steps` 是這一輪執行過的工具 `[{"tool", "args", "ok", "error"?, "job"?}]`，`job` 是工具送出的背景工作 id。
- `made` 是這一輪留在專案上的復原步驟標籤（舊到新，助理自己復原掉的不算）。
- `stopped`：`null` 正常結束；`"cancel"` 被停止；`"limit"` 已用完 12 輪模型呼叫。
- 請求會等到這一輪做完才回應，慢的模型可能要好幾分鐘，請把逾時拉長；進度可聽 SSE 的 `chat` 事件。
- 錯誤：專案不存在、`docs` 裡的文件不存在 404；文字模型沒開 409；模型連不上、金鑰錯誤、回傳格式不對 502；附件太長 413；`messages`、`docs`、`frames` 格式不對 400（都在呼叫模型前檢查）。
- 圖片用 OpenAI 的 `image_url` 內容格式送出（附上的畫面、圖片文件、`view_frame` 與 `read_document` 取得的畫面），一輪最多 12 張。模型不支援圖片而回 502 時，同一次呼叫改成不帶圖重送，並在原位置留一句說明請使用者換模型；APP 記住這個模型（`baseUrl` 加 `model`），之後不再送圖，直到重新啟動。沒帶圖的 502 照常回錯誤。

模型能用的工具：

| 工具 | 做什麼 |
|---|---|
| `project_info` | 專案名稱、尺寸、長度、鏡頭數、每條字幕軌的字幕數、字幕樣式、最近一個復原步驟 |
| `timeline` | 鏡頭與其他軌道的片段、標記（可用 `from`、`to` 限定範圍） |
| `list_captions` | 字幕（可指定軌道、範圍，一次最多 200 則，用 `offset` 翻頁） |
| `apply_ops` | 送一批 ops（第 3 節），一個復原步驟，標籤自動加上「AI 助理：」。含 `shot.*` 時整批包成 `linked`，字幕與聲音跟著畫面移動。對影片鏡頭改 `duration` 會回錯誤（影片鏡頭長度由修剪範圍決定，請改用 `edit` 的 `trim`） |
| `edit` | 一個剪輯指令（3.7 節），含 `stabilize` 的 `on`、`settings`、`stabilizeShots`，以及 `declip`、`lift`、`drop`、`rippleDelete`、`title`、`glossaryFix`、`place`、`moveShots`、`erase` |
| `analyze_picture` | 量一格畫面（3.8 節），回亮度、過曝、平均色的一行說明、測光方式（`metered`：以人物或整體畫面）與建議的白平衡 |
| `auto_color` | 自動白平衡與曝光（3.8 節），一個復原步驟，標籤「AI 助理：自動調色」。`wb` 是 `auto`（預設，自動判斷）、`on`（一律校正）、`off`；不給 `target` 時用 `"auto"`；`subject` 同 3.8 節；每個鏡頭回 `metered` 一行說明測光方式 |
| `auto_stabilize` | 量晃動，自動防抖（3.7.2 節，可給 `maxZoom`），一個復原步驟，標籤「AI 助理：自動防抖」，回每個鏡頭的 `decision`、`jitter`、`zoom`、`reason` 與工作 id |
| `match_camera_color` | 送出對齊主機位色調的背景工作 `camcolor`（3.8.2 節），不改專案：`overlays`（上層片段 id）、`expand`（預設 `file`）、`mask`、`sat`、`refitHand`；回工作 id |
| `camera_color_report` | 讀 `camcolor` 工作的報告（同 `GET .../cam-color/{job}`，去掉比對圖檔名與量測當時的整份 `grade`），每頁 30 段，`offset` 給上一頁的 `next`；工作還沒完成時回狀態。`look` 給最多 4 段片段 id 時，下一則訊息附上這幾段的比對圖（寬 960，模型能看圖時） |
| `apply_camera_color` | 套用 `camcolor` 報告裡指定片段的建議色調（同 `POST .../cam-color/{job}/apply`），一個復原步驟，標籤「AI 助理：對齊主機位色調」；系統提示要求只套用使用者同意的片段 |
| `import_bilingual` | 匯入中英對照（6.1 節）。`doc` 指定一份專案文件；`text`、`doc` 都不給時用附件或訊息提到的唯一一份文字文件 |
| `align_captions`、`transcribe` | 送出語音對齊、語音轉字幕工作 |
| `align_lyrics` | 送出歌詞對齊（KTV）工作：`text` 歌詞、`doc` 專案文件名稱（讀文件內容當歌詞）、`language`；都沒給時用使用者附加的檔案 |
| `job_status` | 查一個背景工作 |
| `undo` | 復原最新一步，只限 AI 助理做的步驟（標籤以「AI 助理：」開頭，或這一輪做的剪輯指令、匯入、自動調色、自動防抖） |
| `view_frame` | 看剪輯線上的畫面：`at`（序列秒數）、`shot` 加 `t`（鏡頭內秒數），或 `times`（最多 6 個序列秒數，用來比較鏡頭）。畫面套用鏡頭調色與調整圖層，縮成 768 px 寬，在下一則訊息當圖片給模型；字幕、標題字卡、上層軌、遮罩與轉場不會畫上。回 `frames`：每格的 `shot`、`name`、`t`（鏡頭內秒數）、`fileTime`（原始檔秒數）、`grades`（套用的調色數）、`at`（序列秒數，鏡頭不在序列時改為 `note`），畫面關閉的鏡頭另有 `off` |
| `list_documents` | 專案文件清單（名稱、`text` 或 `image`、大小） |
| `read_document` | 讀一份專案文件：`offset` 起 `limit` 字（預設 6000，最多 9000），回 `text`、`length`（總字數）、`offset`，還沒讀完時另有 `next`（下一頁的起點）。圖片文件在下一則訊息當圖片給模型 |
| `app_docs` | 讀 APP 自己的文件：`doc` 是 `api`（本文件，預設）或 `manual`（使用說明）。不給 `section`、`find` 時回標題清單；`section` 是標題編號（如 `"3.7"`）或標題文字，長的章節用 `offset` 翻頁；`find` 回含這些字的行（最多 30 行） |
| `call_api` | 在 APP 內部呼叫一個 HTTP 路由，給其他工具沒涵蓋的事：`method`（`GET`、`POST`、`PATCH`）、`path`（`{pid}` 代表開啟中的專案，可帶查詢字串）、`body`。可讀：開啟中專案底下的路由，以及 `/api/styles`、`/api/title-templates`、`/api/jobs`、`/api/system/fonts`。可寫：開啟中專案的 `ops`、`edit`、`analyze`、`auto-color`、`auto-stabilize`、`captions/align`、`captions/bilingual`、`captions/lyrics`、`script`、`script/apply`、`voice-channels`、`voice-clean`、`media/{mid}/p5/link`，`PATCH` 修改意見的決定，以及 `POST /api/jobs`（例如輸出）。復原、歷史紀錄、選檔視窗、上傳、檔案總管與對話本身不開放。`ops` 要自己給項目 id，回應前 12000 字給模型 |

**專案文件**：每個專案的 `docs/` 資料夾（`GET /api/projects/{pid}/docs` 回傳的 `folder`），直接複製進去的檔案也算。支援 `.docx`（段落、表格一列一行用 ` | ` 隔開、Word 註解附在最後）、`.pdf`（逐頁讀文字層，掃描檔沒有文字層時回說明）、`.txt`、`.md`、`.srt`、`.vtt`、`.csv`、`.tsv`、`.json`、`.ass`（UTF-8、UTF-8 BOM、UTF-16、CP950 自動判斷）與圖片（`.png`、`.jpg`、`.jpeg`、`.webp`、`.bmp`、`.gif`）。隱藏檔、Office 暫存檔（`~$` 開頭）與其他類型不列出。

`POST /api/projects/{pid}/chat/cancel {"id"}` 停止那一輪：在下一次呼叫模型前停下，已經送出的模型呼叫會等它回來。找不到進行中的那一輪時回 `{"stopped": false}`。
