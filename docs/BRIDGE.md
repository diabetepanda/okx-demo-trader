# 交易所下單橋接（OKX／Binance）

這是預先搭好的手動下單通道。之後把交易所 API 金鑰放進 GitHub Secrets，就能用 GitHub Actions 的 **Manual Order Bridge** 流程下單、撤單、平倉、查餘額與持倉。

- 程式：`bot/bridge/`（`okx.py`、`binance.py`、`sizing.py`、`engine.py`、`cli.py`）
- 流程：`.github/workflows/manual_order.yml`（只能手動觸發，沒有排程）
- 紀錄：`data` 分支的 `data/manual_orders.jsonl`
- 既有的排程交易（`trade.yml`）、帳本與模擬盤策略完全不受影響；既有的 `bot/okx_client.py` 仍然永久鎖定模擬盤，橋接沒有修改它，只重用它的 OKX 簽章函式。

## 一、安全設計

| 項目 | 做法 |
|---|---|
| 預設試跑 | `dry_run` 預設 `true`。只讀取商品規格、最新價、持倉模式，並列出「將會送出的請求」（簽章與 API key 已遮掉）和驗證結果，不會送出下單、撤單、平倉。 |
| 實盤開關 | `account=live` 時，repo 變數 `LIVE_TRADING_ENABLED` 必須等於 `true`，否則拒絕。 |
| 實盤單筆上限 | `account=live` 還必須設定 repo 變數 `LIVE_MAX_ORDER_NOTIONAL_USDT`（單筆最大名目價值，USDT）。未設定就拒絕；下單名目價值超過上限也拒絕。 |
| 缺少金鑰 | 該交易所／帳戶需要的 secrets 只要少一個就拒絕，並清楚列出缺少哪些名稱。 |
| 防止重複下單 | `clientOrderId` 由 run id 與下單內容自動產生。同一個 run 重跑時，會先查這個編號是否已存在，已存在就不重送。 |
| 數量驗證 | 依交易所商品規格檢查：OKX 的 `lotSz`、`minSz`、`tickSz`；Binance 的 `stepSize`、`minQty`、最小名目價值、`tickSize`。以 USDT 輸入時向下取整，不會超過指定金額。 |
| 金鑰不外露 | 金鑰只從 GitHub Secrets 以環境變數進入流程，不寫進程式、前端、紀錄或輸出。輸出中的簽章、API key、passphrase 一律顯示為 `***`。 |
| 每次都留紀錄 | 不論試跑、成功、被拒絕或出錯，都會在 `data/manual_orders.jsonl` 追加一行 JSON。 |

## 二、要新增的 GitHub Secrets 與 Variables

位置：GitHub repo → Settings → Secrets and variables → Actions。

### Secrets

| 用途 | Secret 名稱 | 狀態 |
|---|---|---|
| OKX 模擬盤 | `OKX_API_KEY`、`OKX_API_SECRET`、`OKX_API_PASSPHRASE` | 已存在（排程交易正在使用），直接沿用 |
| OKX 實盤 | `OKX_LIVE_API_KEY`、`OKX_LIVE_API_SECRET`、`OKX_LIVE_API_PASSPHRASE` | 要用 OKX 實盤時新增 |
| Binance 測試網（`account=demo`） | `BINANCE_TESTNET_API_KEY`、`BINANCE_TESTNET_API_SECRET` | 要用 Binance 測試網時新增 |
| Binance 實盤 | `BINANCE_LIVE_API_KEY`、`BINANCE_LIVE_API_SECRET` | 要用 Binance 實盤時新增 |

Binance 測試網的金鑰要在測試網網站另外申請（現貨：testnet.binance.vision；USDT-M 合約：testnet.binancefuture.com），和實盤金鑰不同。同一組測試網金鑰若兩個測試網都可用，填同一組即可。

### Variables

| 變數名稱 | 用途 |
|---|---|
| `LIVE_TRADING_ENABLED` | 只有等於 `true` 時才允許 `account=live`。目前**沒有建立**，所以任何 live 請求都會被拒絕。 |
| `LIVE_MAX_ORDER_NOTIONAL_USDT` | live 單筆最大名目價值（USDT）。未設定時 live 一律拒絕。 |

## 三、API 金鑰權限

- **只開交易權限，絕對不要開提幣（Withdraw）權限。**
  - OKX：勾選「讀取」和「交易」，不要勾「提幣」。
  - Binance：勾選「Enable Reading」和現貨／合約交易權限，不要勾「Enable Withdrawals」。
- **IP 白名單：**
  - OKX 規定有交易權限的 API key 若未綁定 IP，閒置一段時間會失效；Binance 未綁 IP 的金鑰也有限制。
  - 但 GitHub Actions 的執行機器 IP 每次都不同，而且範圍很大，無法列出固定 IP。
  - 意思是：如果金鑰綁了 IP 白名單，從 GitHub Actions 發出的請求很可能被交易所拒絕；如果不綁，就要接受金鑰外洩時風險較高（所以更不能開提幣權限），OKX 也可能讓未綁 IP 的交易金鑰過期。
  - 若之後需要固定 IP，做法是改用有固定出口 IP 的伺服器或代理，再把那個 IP 加進白名單。目前的橋接沒有這一段。

## 四、怎麼觸發一筆單

在已登入 gh 的電腦上執行（或在 GitHub 網頁 Actions → Manual Order Bridge → Run workflow 填表）：

OKX 模擬盤、BTC-USDT-SWAP、買進、市價、100 USDT 名目價值、試跑：

```bash
gh workflow run manual_order.yml -R diabetepanda/okx-demo-trader \
  -f exchange=okx -f account=demo -f symbol=BTC-USDT-SWAP \
  -f side=buy -f order_type=market -f size=100 -f size_unit=usdt \
  -f dry_run=true -f reason="測試"
```

加上止盈止損（價格）：

```bash
gh workflow run manual_order.yml -R diabetepanda/okx-demo-trader \
  -f exchange=okx -f account=demo -f symbol=BTC-USDT-SWAP \
  -f side=buy -f order_type=market -f size=100 -f size_unit=usdt \
  -f tp=60000 -f sl=40000 -f dry_run=true -f reason="附 TP/SL"
```

Binance USDT-M 合約（Binance 必須明確指定 `market`）：

```bash
gh workflow run manual_order.yml -R diabetepanda/okx-demo-trader \
  -f exchange=binance -f account=demo -f market=usdm -f symbol=BTCUSDT \
  -f side=sell -f order_type=limit -f price=50000 -f size=0.01 -f size_unit=base \
  -f dry_run=true -f reason="測試"
```

查看結果：

```bash
gh run list -R diabetepanda/okx-demo-trader -w manual_order.yml
gh run view <run-id> -R diabetepanda/okx-demo-trader --log
```

確認試跑輸出正確後，才把 `-f dry_run=false` 送出真正的委託。

### 輸入說明

| 輸入 | 說明 |
|---|---|
| `exchange` | `okx` 或 `binance` |
| `account` | `demo`（OKX 模擬盤／Binance 測試網）或 `live` |
| `action` | `place` 下單（預設）、`cancel` 撤單、`close` 平倉、`set_tpsl` 對既有 OKX 合約持倉掛 TP/SL、`balances` 查餘額、`positions` 查持倉 |
| `market` | `auto`（OKX：代號以 `-SWAP` 結尾視為永續，否則視為現貨）、`spot`、`swap`（OKX 永續）、`usdm`（Binance USDT-M 合約）。Binance 現貨與合約代號相同，必須填 `spot` 或 `usdm`。 |
| `symbol` | OKX：`BTC-USDT-SWAP`、`BTC-USDT`；Binance：`BTCUSDT` |
| `side` | `buy` 或 `sell` |
| `order_type` | `market` 或 `limit`（limit 必須填 `price`） |
| `size` | 數量 |
| `size_unit` | `usdt`＝USDT 名目價值（預設）；`contracts`＝OKX 合約張數；`base`＝基礎幣數量（例如 BTC 顆數） |
| `price` | 限價單價格 |
| `tp` / `sl` | 止盈／止損觸發價（選填） |
| `reduce_only` | 只減倉（預設 false） |
| `dry_run` | 預設 true |
| `pos_side` | 雙向持倉模式下平倉或指定方向時填 `long` 或 `short` |
| `order_id` / `client_order_id` | 撤單時指定訂單；`client_order_id` 也可自訂下單編號 |
| `reason` | 下單理由，會寫進紀錄 |

### 各市場的 TP/SL 做法

- OKX 合約／現貨：下單時用 `attachAlgoOrds` 一起附上，觸發後以市價成交。
- OKX 合約既有持倉：`action=set_tpsl`，送出 reduce-only 的策略單。
- Binance USDT-M 合約：主單之後另外送 `POST /fapi/v1/algoOrder` 條件單（`TAKE_PROFIT_MARKET`／`STOP_MARKET`，reduceOnly）。
- Binance 現貨：主單之後另外掛賣出條件單；同時有 TP 和 SL 時用 OCO。限價主單若尚未成交，條件單可能因餘額不足被拒，建議現貨 TP/SL 搭配市價單或等成交後再處理。
- 目前只支援 USDT 計價商品與 USDT 本位永續合約。

## 五、怎麼看紀錄

```bash
gh api -H "Accept: application/vnd.github.raw" \
  "repos/diabetepanda/okx-demo-trader/contents/data/manual_orders.jsonl?ref=data"
```

每一行是一次執行，主要欄位：

| 欄位 | 說明 |
|---|---|
| `ts_taipei` | 台北時間 |
| `run_id` | GitHub Actions run 編號，可對照執行頁面 |
| `inputs` | 當時的全部輸入（含 `reason`） |
| `status` | `dry_run_ok` 試跑成功、`submitted` 已送出、`duplicate_skipped` 重複未重送、`refused` 被防護或驗證拒絕、`error` 交易所或程式錯誤、`read_ok` 查詢成功 |
| `message` | 結果說明或拒絕原因 |
| `validation` | 數量換算與各項檢查 |
| `requests` | 組出的請求；`write: true` 是會改變帳戶的請求，`sent: false` 代表 dry_run 沒有送出。簽章與金鑰已遮掉 |
| `client_order_id` | 自訂訂單編號 |
| `exchange_order_id` | 交易所回傳的訂單編號（試跑時為空） |

注意：`data` 分支同時是 OKX 網站的發布來源，這個紀錄檔會出現在網站的 `data/` 路徑下，但內容不含任何金鑰。
