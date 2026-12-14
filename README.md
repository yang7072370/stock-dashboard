# 台美股雙軌綜合選股系統（TW/US Dual-Track Stock Screener）

結合 **Gmail 每日三報（晨報／晚報／科技夜報）** 的宏觀與地緣政治語意分析，加上 **技術面 × 籌碼面 × 基本面** 量化評分，每日掃描台股高流動性前 500 檔＋美股 S&P 500 & Nasdaq 100（約 1,000 檔），產出「短線波段（Swing）」與「中長線核心（Core）」雙軌選股清單與個人追蹤股健檢。

## 手機隨時編輯追蹤名單（Watchlist）

打開手機的 **Google 試算表 App**，開啟雲端檔案 **「AI選股_追蹤名單」**：
- 連結：https://docs.google.com/spreadsheets/d/1vx3cHKfHEg2ok6hUs-idYPeOBMDpzcT86NO9EWx9ChI/edit?usp=drivesdk
- 欄位格式：`market`（`TW` 或 `US`）｜`ticker`（如 `2330`、`GOOGL`、`TSLA`）｜`name`｜`action`（`watch` 必檢追蹤／`exclude` 強制排除）｜`note`
- 每次系統執行時會自動透過 `gdrive` 同步最新內容。

## 手動執行指令（PowerShell）

```powershell
cd C:\Users\p1234\.gemini\antigravity\scratch\tw-us-stock-screener

# 1. 快速煙霧測試（約 20 檔/市場）
.\.venv\Scripts\python.exe -m src.run_screener --quick-test

# 2. 結合指定日期的宏觀簡報 JSON 執行全市場掃描
.\.venv\Scripts\python.exe -m src.run_screener --macro data\briefings\2026-12-14_macro.json

# 3. 執行單元測試
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

## 輸出報表位置

每次執行皆會在 `reports/YYYY-MM-DD/` 產生：
- `dashboard.html`：單檔離線互動式選股儀表板（直接雙擊於瀏覽器開啟）
- `report.md`：Markdown 歸檔報告
- `email_body.html`：Gmail 最佳化 inline-CSS 選股快報
- `selection_data.json`：完整原始量化指標
