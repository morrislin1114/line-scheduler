# LINE 排班 Bot

數十人群組用的免費 LINE 排班助手。支援新增、查詢、取消班表。

**正式環境資料庫建議：** [使用 Neon 免費 Postgres](#使用-neon-免費資料庫建議正式環境)（設定 `DATABASE_URL`）。

## 功能

| 指令 | 範例 | 說明 |
|------|------|------|
| 新增 | `7/21 9-13` | 沒帶名字 → 排自己（LINE 顯示名稱） |
| 新增 | `7/22 13-19 John` | 有帶名字 → 幫該人排 |
| 新增多行 | 見下方 | 一次貼多行，批次新增 |
| 查詢 | `查詢` | 列出**今日起**全部班表 |
| 查詢 N 天 | `查詢 7` | 列出**今日算起 7 天內**（含今天） |
| 查某日 | `查詢 7/21` | 只看那一天 |
| 查本週／下週 | `查詢 本週` / `查詢 下週` | 週一～週日（也可用本周／下周） |
| 查本月／下個月 | `查詢 本月` / `查詢 下個月` | 整曆月（也可用下月） |
| 查詢人名 | `查詢 Morris` | 只看該人今日起班表 |
| 查詢自己 | `查詢 我` | 依你的 LINE 顯示名稱篩選 |
| 組合 | `查詢 本月 Morris`、`查詢 7/21 我` | 範圍 + 人名 |
| 取消 | `取消 7/21 9-13` | 該時段**最新一筆**（**任何人**，可不寫名字） |
| 取消 | `取消 7/22 13-19 John` | 只取消 John 該時段最新一筆 |
| 說明 | `說明` | 指令說明 |
| 群組ID | `群組ID`、`group id` | 回覆這個聊天的 ID，方便複製。群組回 groupId；多人聊天室標明目前為聊天室並回 roomId；1對1 說明非群組並回 userId。`群組id`、`groupid` 也可以 |
| 翻譯 | `翻譯 早安` | 中文 → 印尼文 |
| 翻譯 | `翻譯 Selamat pagi` | 印尼文 → 繁體中文 |
| 指定方向 | `翻印尼 …` / `翻中文 …` | 強制翻成印尼文或中文 |
| 印尼文指令 | `terjemahkan Selamat pagi` | 跟「翻譯」一樣，自動判斷方向 |
| 印尼文指定方向 | `terjemahkan ke Indonesia …` / `terjemahkan ke bahasa Cina …` | 強制翻成印尼文或中文 |
| 問答 | `機器人 台北現在幾點` | 把後面的問題交給 Grok 回答 |
| 列印 | 對檔案或圖片按「回覆」後輸入 `列印` | 上傳到 7-ELEVEN ibon，回傳取件編號與 QR Code |

### 多行批次新增範例

同一則訊息可貼多行（每行一筆）：

```
7/21 9-12 Morris
7/22 9-21 Kelly
7/23 13-21 Annie
```

回覆會像：

```
✅ 已新增 3 筆

7/21（二） 09:00–12:00  Morris
7/22（三） 09:00–21:00  Kelly
7/23（四） 13:00–21:00  Annie
```

取消也可多行，例如：

```
取消 7/21 9-12 Morris
取消 7/22 9-21 Kelly
```

- 時間為 24 小時制整點，例如 `9-13`、`13-19`
- **可重複排班**（同人同時段可多筆，不擋衝突）
- 非指令的文字不會回覆，避免洗版（印尼文聊天也不會自動翻）
- 語音訊息會自動轉成文字，並標出發言的人
- 群組、聊天室與 1對1 的近期訊息會暫存 7 天，可用 `GET /api/messages` 查詢
- 時區：`Asia/Taipei`

### 中文／印尼文翻譯

```
翻譯 明天早上九點見
翻印尼 請帶證件
翻中文 Besok masuk jam 9
terjemahkan Selamat pagi
terjemahkan ke Indonesia 明天九點見
terjemahkan ke bahasa Cina Besok masuk jam 9
```

多行時第一行寫 `翻譯`，下面貼原文。沒指定方向時：整段以中文為主就翻成印尼文，以印尼文為主就翻成繁體中文。

需要環境變數 `XAI_API_KEY`（到 [xAI Console](https://console.x.ai/) 建立 API key）。模型預設 `grok-4.7`，可用 `XAI_MODEL` 覆寫。沒設定金鑰時，排班仍可用，翻譯和問答會回覆尚未設定。

### 問答

```
機器人 台北現在幾點？
機器人
為什麼天空是藍色的？
```

`機器人` 後面整段都是問題，可以多行。每次只看這一則，不會記得上一題，也不會查班表。一般聊天（沒有「機器人」）仍然不回覆。跟翻譯共用 `XAI_API_KEY`。回答超過 LINE 單則上限時會截斷。

### 語音轉文字

有人在群組傳 LINE 語音時，bot 會下載那段錄音、轉成文字，再回覆在同一個聊天室。中文和印尼文都會自動判斷。回覆像這樣：

```
語音 Kelly
明天早上九點見
```

印尼文錄音的標題是 `Suara`，內容維持印尼文。中文錄音會轉成台灣用的繁體中文。同一把 `XAI_API_KEY`，語音轉文字大約每小時 0.10 美元。超過 10 分鐘的錄音不會轉。

### ibon 雲端列印

在群組或多人聊天室裡，有人上傳檔案或傳送圖片後，任何人對那則訊息按「回覆」並輸入 `列印`，bot 會下載原檔、上傳到 7-ELEVEN ibon，再回覆取件編號、列印期限（台北時間）和 QR Code 圖卡。到 ibon 掃描 QR Code 或輸入 10 碼取件編號即可列印。

- 只處理 LINE 本身託管的 `file` / `image` 訊息（`contentProvider.type` 為 `line` 或未提供）。外部來源的檔案不會記錄。
- 支援副檔名：`pdf`、`doc`、`docx`、`ppt`、`pptx`、`xls`、`xlsx`、`jpg`、`jpeg`、`png`、`gif`、`bmp`、`txt`、`ini`（不分大小寫）。單檔上限預設 10 MB。
- 圖片沒有原始檔名，會依下載的 Content-Type 命名為 `line_image_<訊息ID末6碼>.jpg` 這類檔名。
- 檔案中繼資料保留 7 天。檔案內容不會寫進資料庫或長期留在磁碟。
- 同一則檔案在 72 小時內且尚未超過列印期限時，再次回覆「列印」會重用原本的取件編號，不會重複上傳 ibon。
- 直接輸入「列印」但沒有回覆某則訊息、回覆的不是近期檔案／圖片、格式不支援、超過大小、檔案過期、或群組不在白名單時，會回覆繁體中文說明。
- 完成後優先用 Reply 回傳文字＋圖片；若 replyToken 失效再改用 Push。

QR 圖卡若系統有中文字型，會顯示「7-ELEVEN ibon 雲端列印」「取件編號」「列印期限」「檔名」。若容器沒有中文字型（常見於精簡 Linux / Render），會改用英文標籤，避免出現方框亂碼。圖卡存在既有的 `/media/{token}.png`，保存 72 小時。

### 查詢回覆範例

```
📅 排班一覽（今日起）

7/21（二）
  09:00–13:00  Morris
  13:00–19:00  John

共 2 筆
```

## 技術

- Python 3.11+ / FastAPI
- **資料庫**：優先 `DATABASE_URL` → **PostgreSQL**（建議 Neon 免費）；未設定則 **SQLite**
- LINE Messaging API（Webhook、Reply，以及需金鑰的 Push）
- 翻譯與問答：xAI Responses API（`XAI_API_KEY`，預設模型 `grok-4.7`）

## 快速開始（本機）

### 1. 安裝

```bash
cd line-scheduler
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

編輯 `.env`：

```bash
LINE_CHANNEL_SECRET=你的_Channel_Secret
LINE_CHANNEL_ACCESS_TOKEN=你的_Channel_Access_Token
# 本機可用 SQLite：
DATABASE_PATH=./data/shifts.db
# 或改用 Postgres（有設 DATABASE_URL 時會忽略 SQLite）：
# DATABASE_URL=postgresql://user:pass@host/db?sslmode=require
# 翻譯與「機器人」問答（沒設也能排班，只是這兩項會回覆尚未設定）：
# XAI_API_KEY=your_xai_api_key
# 主動推播（沒設則 POST /api/push 回 503，不會開放無認證推播）：
# PUSH_API_KEY=your_push_api_key
# 選用白名單，逗號分隔。空白代表不限制對象：
# PUSH_ALLOWED_TO=Uxxxxxxxx,Cxxxxxxxx
# 內嵌圖片的公開網址。沒設會依請求自動推導（Render 不用另外加）：
# PUBLIC_BASE_URL=https://your-service.onrender.com
# 內嵌圖片保存秒數，預設 7 天（604800）：
# MEDIA_TTL_SECONDS=604800
# ibon 列印：空白代表所有群組／聊天室都可用
# IBON_ALLOWED_GROUP_IDS=
# IBON_FV=4.2.6
# IBON_MAX_FILE_BYTES=10485760
# 近期訊息保存秒數，預設 7 天（604800）；無效或非正數會回到預設：
# MESSAGE_HISTORY_TTL_SECONDS=604800
# 近期訊息白名單，與 PUSH_ALLOWED_TO 無關。沒設或空白則不記錄、查詢回 503：
# MESSAGES_ALLOWED_TO=Cxxxxxxxx
```

### 2. 建立 LINE Messaging API Channel

1. 開啟 [LINE Developers Console](https://developers.line.biz/console/)
2. 建立 Provider → 建立 **Messaging API** channel
3. 在 channel 基本設定取得 **Channel secret**
4. 在 **Messaging API** 分頁發行 **Channel access token**
5. 到 [LINE Official Account Manager](https://manager.line.biz/)：
   - 回應設定：關閉「自動回應訊息」「歡迎訊息」較不易打架
   - 啟用 **Webhook**
   - 允許 bot 加入群組（群組／多人聊天相關權限）

### 3. 啟動服務

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

健康檢查：`http://localhost:8000/health`

### 4. 用 ngrok 暴露 webhook

```bash
ngrok http 8000
```

在 LINE Developers Console → Messaging API → Webhook URL：

```
https://<你的-ngrok-網域>/webhook
```

按 Verify。成功後把 bot 加進排班群組即可使用。

> 本機除錯若暫時跳過簽章驗證，可設 `SKIP_SIGNATURE_VERIFY=true`（**正式環境請關閉**）。

## 主動推播 API

群組裡的指令仍用 Reply 回覆。若要從外部系統主動發 LINE 訊息，呼叫 `POST /api/push`。沒有設定 `PUSH_API_KEY` 時此端點回 **503**，不會開放無認證推播。

| 變數 | 說明 |
|------|------|
| `PUSH_API_KEY` | 推播 API 金鑰。未設定或空白時，`POST /api/push` 回 503 |
| `PUSH_ALLOWED_TO` | 選用。允許的 userId、groupId 或 roomId，以逗號分隔。各項會去掉前後空白，空項目會忽略。留空表示不限制對象。正式環境建議設定白名單 |
| `PUBLIC_BASE_URL` | 選用。內嵌圖片的公開網址，結尾 `/` 會去掉。沒設就依請求的 `X-Forwarded-Proto` 與 `X-Forwarded-Host`／`Host` 推導。Render 不用加 |
| `MEDIA_TTL_SECONDS` | 選用。內嵌圖片保存秒數，預設 `604800`（7 天） |
| `IBON_ALLOWED_GROUP_IDS` | 選用。允許使用 ibon 列印的 groupId／roomId，逗號分隔。空白或未設定表示全部群組與聊天室都可用 |
| `IBON_FV` | 選用。ibon 網頁版前端版本（GetEntry 的 `fV` 與 GetPincode 的 `FV`）。預設 `4.2.6` |
| `IBON_MAX_FILE_BYTES` | 選用。ibon 列印單檔上限（bytes）。預設 `10485760`（10 MB） |
| `MESSAGE_HISTORY_TTL_SECONDS` | 選用。近期訊息保存秒數。預設 `604800`（7 天）。空白、無效或非正數時回到預設 |
| `MESSAGES_ALLOWED_TO` | 記錄與查詢近期訊息的 source_id 白名單，逗號分隔，與 `PUSH_ALLOWED_TO` 無關。沒設或空白時不寫入 `group_messages`，`GET /api/messages` 回 503 |

認證擇一即可（金鑰用常數時間比較，錯誤或沒帶都回 **401**）：

- `Authorization: Bearer <PUSH_API_KEY>`（`Bearer` 不分大小寫，前後與多餘空白會忽略）
- `X-API-Key: <PUSH_API_KEY>`

`to` 可填「群組ID」指令回覆的 groupId、roomId，或使用者的 userId。`text` 與 `messages` 請二擇一。

- `text`：一則文字。不可為空白，最多 5000 字。
- `messages`：1 到 5 則，可以是純字串，或 LINE 訊息物件，兩者可混在同一陣列。

訊息物件：

| 種類 | 格式 |
|------|------|
| 文字 | `{"type":"text","text":"..."}`。規則與純字串相同 |
| 外部圖片 | `{"type":"image","originalContentUrl":"https://...","previewImageUrl":"https://..."}`。`previewImageUrl` 可省略，省略時與 `originalContentUrl` 相同。兩個網址都必須是 `https://` |
| 內嵌圖片 | `{"type":"image","imageBase64":"<base64 或 data:image/...;base64,...>"}`。只接受 PNG、JPEG，解碼後最大 5 MB |

同一則圖片不要同時給 `imageBase64` 和 `originalContentUrl`。

```bash
curl -X POST https://你的網址/api/push \
  -H "Authorization: Bearer $PUSH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"to":"Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx","text":"排班提醒：明天 9:00"}'
```

```bash
curl -X POST https://你的網址/api/push \
  -H "X-API-Key: $PUSH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"to":"Cxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx","messages":["第一則","第二則"]}'
```

外部 HTTPS 圖片（預覽網址可省略）：

```bash
curl -X POST https://你的網址/api/push \
  -H "Authorization: Bearer $PUSH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"to":"Cxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx","messages":["排班提醒",{"type":"image","originalContentUrl":"https://example.com/shift.png","previewImageUrl":"https://example.com/shift-preview.png"}]}'
```

內嵌圖片會先存進資料庫，再轉成 LINE 圖片訊息。網址是 `{公開網址}/media/{token}.png` 或 `.jpg`。`token` 是 256-bit 亂數，沒有另外的登入檢查。LINE 的伺服器會來抓這張圖，所以服務必須能從公網用 HTTPS 打開。

在 Render 上不用為這件事新增環境變數：沒設 `PUBLIC_BASE_URL` 時，程式用請求的 `X-Forwarded-Proto` 與 `X-Forwarded-Host`（或 `Host`）組成 `https://` 網址。若自動推導的網址不對，再設 `PUBLIC_BASE_URL`（結尾的 `/` 會去掉）。

圖片預設保存 7 天（`MEDIA_TTL_SECONDS`，預設 `604800`）。過期、檔名不合、副檔名和實際格式不符，`GET` 與 `HEAD /media/{token}.ext` 都回 **404**。找得到時直接回傳圖片 bytes（`Content-Type` 為 `image/png` 或 `image/jpeg`，`Cache-Control: public, max-age=86400`），不會轉址。

```bash
curl -X POST https://你的網址/api/push \
  -H "Authorization: Bearer $PUSH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"to":"Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx","messages":[{"type":"text","text":"請看班表"},{"type":"image","imageBase64":"data:image/png;base64,iVBORw0KGgo..."}]}'
```

成功時回 **200**：

```json
{"ok": true, "to": "Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx", "message_count": 1}
```

| 狀態碼 | 情況 |
|--------|------|
| 200 | 已交給 LINE |
| 401 | 沒帶金鑰或金鑰錯誤 |
| 403 | 有設 `PUSH_ALLOWED_TO`，但 `to` 不在名單內 |
| 422 | 請求不符合規格（`to` 空白、訊息空白、超過 5 則、超過 5000 字、同時給 `text` 與 `messages`、兩者都沒給、圖片網址不是 `https://`、同時給兩種圖片來源、base64 壞掉、不是 PNG/JPEG、超過 5 MB、body 不是合法 UTF-8） |
| 502 | LINE API 呼叫失敗（回應與錯誤日誌不會帶出 channel access token 或 push API key） |
| 503 | 尚未設定 `PUSH_API_KEY`，或尚未設定 `LINE_CHANNEL_ACCESS_TOKEN` |

健康檢查的 `has_push_api_key` 為 `true` 或 `false`，用來確認 Render 是否已讀到金鑰，不會回傳金鑰本身。主動推播會計入 LINE 訊息則數。圖片也算一則。

## 近期訊息查詢 API

只有 `MESSAGES_ALLOWED_TO` 列出的 source_id 會寫入 `group_messages`。沒設或空白時 webhook **不會**記錄任何訊息。預設保留 7 天。文字存原文；圖片、檔案、貼圖、語音、影片、位置分別存成 `[圖片]`、`[檔案: 檔名]`、`[貼圖]`、`[語音]`、`[影片]`、`[位置]`。同一則 `message.id` 重送不會重複寫入。發訊者暱稱先看記憶體快取，沒有就先寫空字串，再於背景向 LINE 查詢並回填；查不到會做短時間負向快取，不會拖慢 webhook。

`GET /api/messages` 使用與 `POST /api/push` 相同的金鑰：`Authorization: Bearer <PUSH_API_KEY>` 或 `X-API-Key`。沒設 `PUSH_API_KEY` 回 **503**，沒帶或帶錯金鑰回 **401**。沒設或空白 `MESSAGES_ALLOWED_TO` 也回 **503**。回應帶 `Cache-Control: no-store`。

| 參數 | 說明 |
|------|------|
| `to` | 必填。groupId、roomId 或 userId。缺少或空白回 **400** |
| `since` | 選填。ISO-8601（可帶 `Z`、時區偏移，或不帶時區並視為 UTC）或 Unix 秒數。只回傳 **嚴格晚於** 該時間的訊息。格式錯誤回 **400** |
| `limit` | 選填。預設 `20`。非正整數回 **400**。大於 `100` 會降成 `100` |

`to` 必須在 `MESSAGES_ALLOWED_TO` 內，否則回 **403**。不會改用 `PUSH_ALLOWED_TO`。

回傳的 `messages` 是符合條件的**最新** `limit` 筆，再依時間由舊到新排列，方便語音依序唸出。`created_at` 為 UTC ISO-8601，含毫秒，結尾是 `Z`，例如 `2026-12-31T09:05:02.250Z`。把上一筆回傳的 `created_at` 原樣當作下一次的 `since`，不會重複拿到同一則。

```bash
curl "https://你的網址/api/messages?to=Cxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx&limit=20" \
  -H "Authorization: Bearer $PUSH_API_KEY"
```

成功時回 **200**：

```json
{
  "ok": true,
  "to": "Cxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
  "count": 1,
  "messages": [
    {
      "id": 1,
      "message_id": "1234567890",
      "user_id": "Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
      "display_name": "柔柔",
      "message_type": "text",
      "text": "好，路上小心！",
      "created_at": "2026-12-31T09:05:00.000Z"
    }
  ]
}
```

沒有符合的訊息時，`count` 為 `0`，`messages` 為 `[]`。

## 部署到 Render（新手逐步）

Repo 已在 GitHub：https://github.com/morrislin1114/line-scheduler

### A. 註冊 / 登入 Render

1. 開啟 https://render.com/ → **Get Started**
2. 建議用 **GitHub** 帳號登入（之後才能一鍵連 repo）
3. 授權 Render 讀取你的 GitHub（至少允許 `line-scheduler` 這個 repo）

### B. 建立 Web Service

1. 登入後到 Dashboard → **New +** → **Web Service**
2. 若出現 Connect GitHub：選 **Connect account** / 授權
3. 在 repo 列表找到 **`morrislin1114/line-scheduler`** → **Connect**
4. 填寫設定（名稱可自訂）：

| 欄位 | 請填 |
|------|------|
| **Name** | `line-scheduler`（會變成網址的一部分） |
| **Region** | 選離台灣近的，例如 Singapore（若有）或預設 |
| **Branch** | `main` |
| **Root Directory** | 留空 |
| **Runtime** | `Python 3` |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| **Instance Type** | **Free** |

5. 展開 **Environment Variables** → **Add Environment Variable**，新增：

| Key | Value |
|-----|--------|
| `LINE_CHANNEL_SECRET` | LINE Developers → Channel → Basic settings 的 **Channel secret** |
| `LINE_CHANNEL_ACCESS_TOKEN` | Messaging API 分頁的 **Channel access token**（長字串） |
| `DATABASE_URL` | **先做下方「使用 Neon 免費資料庫」**，再把連線字串貼這裡 |
| `XAI_API_KEY` | 翻譯用。到 [xAI Console](https://console.x.ai/) 建立 API key。沒設則翻譯不可用，排班不受影響 |
| `PUSH_API_KEY` | 選用。`POST /api/push` 的金鑰。沒設則該端點回 503 |
| `PUSH_ALLOWED_TO` | 選用。允許推播的 userId／groupId／roomId，逗號分隔。留空表示不限制 |
| `MESSAGES_ALLOWED_TO` | 近期訊息白名單，逗號分隔。沒設或空白則不記錄訊息，`GET /api/messages` 回 503。與 `PUSH_ALLOWED_TO` 無關 |
| `MESSAGE_HISTORY_TTL_SECONDS` | 選用。近期訊息保存秒數，預設 `604800`（7 天） |
| `IBON_ALLOWED_GROUP_IDS` | 選用。允許 ibon 列印的 groupId／roomId，逗號分隔。空白表示全部群組／聊天室可用 |
| `IBON_FV` | 選用。ibon 前端版本，預設 `4.2.6` |
| `IBON_MAX_FILE_BYTES` | 選用。ibon 列印單檔上限 bytes，預設 `10485760`（10 MB） |

內嵌圖片**不用**再加環境變數。`PUBLIC_BASE_URL` 與 `MEDIA_TTL_SECONDS` 都是選用；沒設時網址會依 Render 的代理標頭推導，圖片保存 7 天。ibon 列印也不必新增環境變數；上面三個都是選用。

> 正式排班**強烈建議**設 `DATABASE_URL`（Neon）。  
> 若暫時不加，可設 `DATABASE_PATH=/tmp/shifts.db`，但 Render 重啟／sleep **可能整包掉班表**。

6. 按 **Create Web Service**（或 Deploy Web Service）
7. 等 Logs 出現類似 `Uvicorn running on...` / 狀態變 **Live**（第一次可能 3–10 分鐘）
8. 複製服務網址，例如：

   `https://line-scheduler-xxxx.onrender.com`

9. 瀏覽器開：`https://你的網址/health`  
   - 有接 Neon：`{"status":"ok","db":"postgres","db_ok":"true",...}`  
   - 只有 SQLite：`"db":"sqlite"`（不建議當正式環境）

### C. 把 Webhook 接到 LINE

1. [LINE Developers Console](https://developers.line.biz/console/) → 你的 Messaging API channel  
2. **Messaging API** 分頁 → **Webhook URL** 填：

   ```text
   https://你的-render-網址.onrender.com/webhook
   ```

3. 打開 **Use webhook**  
4. 按 **Verify**（成功會顯示成功；若失敗等 Render 醒來再按一次，免費版有冷啟動）  
5. 建議關閉：自動回應訊息、歡迎訊息（在 [OA Manager](https://manager.line.biz/)）  
6. 確認 bot 可加入群組（**Allow bot to join group chats**）→ 把官方帳號 **加入排班群組**  
7. 在群組試：

   - `說明`
   - `7/21 9-13`
   - `查詢` / `查詢 7`

### D. 之後改程式怎麼更新？

本機改完後：

```bash
git add -A && git commit -m "your message" && git push
```

Render 若已開 **Auto-Deploy**，推到 `main` 會自動重新部署。

---

## 使用 Neon 免費資料庫（建議正式環境）

Render Free 的 Web 磁碟**不持久**（sleep／重啟常清檔）。班表應存在 **外部 Postgres**。  
本專案建議使用 [Neon](https://neon.tech/) 免費方案：長期可用、不需信用卡也能開始（以官網當下方案為準）。

### 為什麼用 Neon？

| 方案 | 說明 |
|------|------|
| **Neon Free（建議）** | 資料在雲端 Postgres；Render 重啟**不會**清班表 |
| Render 本機 SQLite | 設定簡單，但 Free 上**易掉資料** |
| Render Free Postgres | 也可用，但整顆 DB 約 **建立後 30 天到期**（不是只刪舊資料） |

程式只要讀環境變數 **`DATABASE_URL`**，**不用改 code、不用手動建表**（啟動時會自動建立 `shifts`、推播圖片用的 `push_media`、ibon 列印用的 `line_files` 與 `ibon_jobs`，以及近期訊息用的 `group_messages`）。

### 步驟 1：註冊 Neon 並建立專案

1. 開啟 https://console.neon.tech/ （或 https://neon.tech/ → Sign up）
2. 建議用 **GitHub** 登入（較快）
3. 若提示建立組織／專案，依畫面操作
4. **Create a project**（或 New Project）：
   - **Project name**：例如 `line-scheduler`
   - **Postgres version**：預設即可
   - **Region**：選離你近的（若有 **Singapore / Asia** 可優先；沒有就用預設）
5. 按建立，等專案就緒

### 步驟 2：複製連線字串（Connection string）

1. 進入剛建好的 Project Dashboard  
2. 找到 **Connection string** / **Connect** 區塊  
3. 連線方式選：
   - **Connection string**
   - 驅動選 **PostgreSQL** / 一般 URI 即可（不要選 Prisma 專用格式也沒關係，重點是下面這種 URL）
4. 建議勾選／確認有 **`sslmode=require`**（Neon 通常預設會帶）  
5. 複製整段 URI，格式類似：

   ```text
   postgresql://neondb_owner:你的密碼@ep-cool-name-a1b2c3d4.ap-southeast-1.aws.neon.tech/neondb?sslmode=require
   ```

6. **密碼只顯示一次或藏在字串裡**：請整段複製，不要只複製一半  
7. 這串字**等同密碼**，不要貼到公開 GitHub Issue／群組

> 若介面有 **Pooled connection** 與 **Direct**：  
> - 給 Render 這種少數連線的 Web Service，**兩種通常都能用**  
> - 先用畫面上預設的 **URI** 即可；若連線失敗再換另一種試  

### 步驟 3：填進 Render 環境變數

1. 開啟 [Render Dashboard](https://dashboard.render.com/)  
2. 點你的 **Web Service**（`line-scheduler`）  
3. 上方選 **Environment**  
4. **Add Environment Variable**：

   | Key | Value |
   |-----|--------|
   | `DATABASE_URL` | 步驟 2 複製的**整段** `postgresql://...` |

5. 若以前有設 `DATABASE_PATH=/tmp/shifts.db`：
   - **可留著**（有 `DATABASE_URL` 時程式會**優先用 Neon，忽略 SQLite**）  
   - 或刪掉也可以  
6. 按 **Save Changes**

### 步驟 4：重新部署並確認

1. 到 **Manual Deploy** → **Deploy latest commit**（或 Save 後若有提示重新部署就照做）  
2. 等狀態變 **Live**  
3. 瀏覽器開啟：

   ```text
   https://你的-render-網址.onrender.com/health
   ```

4. **成功**應類似：

   ```json
   {
     "status": "ok",
     "db": "postgres",
     "db_ok": "true",
     "has_secret": "true",
     "has_token": "true",
     "has_push_api_key": false
   }
   ```

| `/health` 結果 | 意思 |
|----------------|------|
| `"db":"postgres","db_ok":"true"` | Neon 已接上，可正式用 |
| `"db":"sqlite"` | 沒讀到 `DATABASE_URL`（檢查 Key 名稱是否完全是 `DATABASE_URL`、是否已 Save + Redeploy） |
| `"db_ok":"false"` / `status":"degraded"` | 連線失敗（密碼錯、字串被截斷、缺 `sslmode=require`、Neon 專案暫停） |
| `"has_push_api_key": true` | 已讀到 `PUSH_API_KEY`（回應只有布林值，不會帶出金鑰） |
| `"has_push_api_key": false` | 尚未設定推播金鑰，`POST /api/push` 會回 503 |
| 網站打不開 | Render 在 sleep：多等 30–60 秒再重整 |

5. 在 LINE 群組測試：

   ```text
   7/21 9-12 Morris
   7/22 9-21 Kelly
   ```

   再送 `查詢`。  
6. （可選）到 Neon Console → **Tables** / SQL Editor，應能看到 `shifts` 表與資料。

### 步驟 5：本機也想連同一顆 Neon 時（可選）

編輯專案根目錄 `.env`（**不要 commit 到 Git**）：

```bash
LINE_CHANNEL_SECRET=...
LINE_CHANNEL_ACCESS_TOKEN=...
DATABASE_URL=postgresql://neondb_owner:你的密碼@ep-xxxx.neon.tech/neondb?sslmode=require
```

```bash
source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

開 `http://localhost:8000/health`，同樣應看到 `"db":"postgres"`。  
注意：本機與 Render 共用同一顆 DB 時，**班表資料是同一份**。

### 常見問題

| 問題 | 處理 |
|------|------|
| Render 已設 `DATABASE_URL` 但 health 仍是 `sqlite` | Key 必須完全是 `DATABASE_URL`；改完要 **Save + Redeploy**；Logs 裡應有 `ShiftStore backend=postgres` |
| `db_ok` 為 false | 重新從 Neon 複製 URI；確認密碼特殊字元完整；URL 需含 `sslmode=require` |
| 會不會要手動建表？ | **不用**。App 啟動會建立 `shifts`、`push_media`、`line_files`、`ibon_jobs` 與 `group_messages` |
| Neon 免費會不會 30 天刪整庫？ | **不會像 Render Free Postgres 那樣 30 天到期砍庫**（仍受 Neon 免費方案用量限制，以官網為準） |
| 連線字串洩漏了怎麼辦？ | 到 Neon 重設角色密碼 / 換連線密，並更新 Render 的 `DATABASE_URL` |
| 舊的 SQLite 資料會自動搬到 Neon 嗎？ | **不會**。接上 Neon 後是新庫；需在群組重新輸入排班，或自行匯出匯入 |

### 注意：免費方案其他限制

- Render **Free** Web 一段時間沒流量會**睡著**，第一次回應可能慢 30–60 秒（DB 在 Neon 上，醒來後資料仍在）。
- LINE 免費訊息有月額度。群組指令使用 Reply。`POST /api/push` 是另外的主動推播，有設定 `PUSH_API_KEY` 才會啟用，同樣計入 LINE 訊息則數。

## 開發與測試

```bash
source .venv/bin/activate
pytest -q
```

## 專案結構

```
app/
  main.py          # /webhook, /health, /api/push, /api/messages, /media
  config.py
  parser.py        # 指令解析
  service.py       # 業務邏輯
  storage.py       # Postgres / SQLite
  message_history.py  # 近期訊息摘要與查詢參數
  formatter.py     # 回覆格式
  line_client.py   # 簽章、reply、push、顯示名稱
  translator.py    # 中文↔印尼文（xAI）
  transcriber.py   # 語音轉文字（xAI）
  ibon_client.py   # ibon 雲端列印 HTTP API
  ibon_card.py     # 取件 QR Code 圖卡
  ibon_print.py    # 群組「列印」流程
  models.py
tests/
```

## 行為細節

- 日期 `M/D`：預設當年；若早於今天（台北）則視為明年
- 取消只寫時段：刪該日該時段**任何人**的最新一筆；有寫名字則只刪該人
- 取消有名字：`person_name` 不分大小寫完全比對
- 每次取消只刪**最新一筆**；若有重複需取消多次
- 時間顯示為 24 小時制整點，例如 `09–13`（不顯示分鐘）
- 多群組資料以 `groupId` 隔離；1:1 聊天也可測（獨立空間）
- 傳送「群組ID」（或 `群組id`／`groupid`／`group id`，大小寫與前後空白不拘）可取得目前聊天的 ID。群組回 groupId；多人聊天室會標明目前為聊天室並回 roomId；1對1 會說明非群組，並回覆原始 userId
- 群組或聊天室對近期檔案／圖片回覆「列印」會上傳 ibon。中繼資料在 `line_files` 保留 7 天；取件編號在 `ibon_jobs` 保留 72 小時
- 只有 `MESSAGES_ALLOWED_TO` 列出的 source_id 會寫入 `group_messages`，預設保留 7 天（`MESSAGE_HISTORY_TTL_SECONDS`）。沒設白名單則不記錄。`GET /api/messages` 可依 `to`／`since`／`limit` 查詢，認證方式與 `POST /api/push` 相同，且同樣要求該白名單
