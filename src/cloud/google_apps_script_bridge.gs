/**
 * 台美股雙軌綜合選股系統 — Google Apps Script 私人橋接（方案 B）
 *
 * 部署步驟（約 1 分鐘）：
 * 1. 前往 https://script.google.com → 點左上角「新專案」
 * 2. 刪除預設程式碼，將本檔案完整貼上，並把下方 BRIDGE_SECRET 改成你自訂的一組密碼（建議 20 碼以上英數）
 * 3. 按 Ctrl+S 存檔 → 點右上角「部署」→「新增部署作業」
 * 4. 類型選「網頁應用程式」：
 *    - 執行身分：「我 (yang7072370@gmail.com)」
 *    - 誰可以存取：「所有人」（※放心，所有請求皆強制驗證 BRIDGE_SECRET，沒有密鑰會直接拒絕）
 * 5. 按「部署」→ 完成 Google 授權 → 複製產生的「網頁應用程式網址」（https://script.google.com/macros/s/.../exec）
 * 6. 將「網址」與「BRIDGE_SECRET」分別填入 GitHub Secrets 的 GAS_BRIDGE_URL 與 GAS_BRIDGE_SECRET
 */

const BRIDGE_SECRET = "請換成你自訂的20碼以上隨機英數密鑰";
const WATCHLIST_SHEET_ID = "1vx3cHKfHEg2ok6hUs-idYPeOBMDpzcT86NO9EWx9ChI";
const BRIEFING_MARKERS = ["【每日晨報】", "【每日晚報】", "【科技夜報】"];

function jsonOut(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function isAuthorized(key) {
  return Boolean(key) && key === BRIDGE_SECRET && BRIDGE_SECRET.indexOf("請換成") === -1;
}

function doGet(e) {
  const params = (e && e.parameter) || {};
  if (!isAuthorized(params.key)) {
    return jsonOut({ ok: false, error: "unauthorized" });
  }

  const action = params.action || "ping";
  if (action === "ping") {
    return jsonOut({ ok: true, status: "ready", time: new Date().toISOString() });
  }

  if (action === "briefings") {
    return jsonOut({ ok: true, briefings: getLatestBriefings_() });
  }

  if (action === "watchlist") {
    return jsonOut({ ok: true, csv: getWatchlistCsv_() });
  }

  return jsonOut({ ok: false, error: "unknown_action" });
}

function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const body = JSON.parse(raw);
    if (!isAuthorized(body.key)) {
      return jsonOut({ ok: false, error: "unauthorized" });
    }
    if (body.action === "send_report") {
      const toAddr = Session.getEffectiveUser().getEmail();
      const subject = body.subject || "【AI選股日報】台美股雙軌綜合選股";
      const htmlBody = body.html_body || "";
      GmailApp.sendEmail(
        toAddr,
        subject,
        "請使用支援 HTML 的郵件閱讀器檢視今日台美股雙軌綜合選股日報。",
        { htmlBody: htmlBody }
      );
      return jsonOut({ ok: true, sent: true, to: toAddr });
    }
    return jsonOut({ ok: false, error: "unknown_action" });
  } catch (err) {
    return jsonOut({ ok: false, error: String(err) });
  }
}

function getLatestBriefings_() {
  const threads = GmailApp.search("from:me newer_than:4d", 0, 25);
  const found = {};

  for (let i = 0; i < threads.length; i++) {
    const msgs = threads[i].getMessages();
    for (let j = msgs.length - 1; j >= 0; j--) {
      const msg = msgs[j];
      const subject = msg.getSubject() || "";
      for (let k = 0; k < BRIEFING_MARKERS.length; k++) {
        const marker = BRIEFING_MARKERS[k];
        if (subject.indexOf(marker) !== -1 && !found[marker]) {
          found[marker] = {
            marker: marker,
            subject: subject,
            date: msg.getDate().toISOString(),
            body: (msg.getPlainBody() || "").slice(0, 12000)
          };
        }
      }
    }
    if (Object.keys(found).length === BRIEFING_MARKERS.length) {
      break;
    }
  }

  const ordered = [];
  for (let k = 0; k < BRIEFING_MARKERS.length; k++) {
    const m = BRIEFING_MARKERS[k];
    if (found[m]) ordered.push(found[m]);
  }
  return ordered;
}

function getWatchlistCsv_() {
  const ss = SpreadsheetApp.openById(WATCHLIST_SHEET_ID);
  const sheet = ss.getSheets()[0];
  const values = sheet.getDataRange().getValues();
  const lines = values.map(function (row) {
    return row.map(function (cell) {
      const s = String(cell === null || cell === undefined ? "" : cell);
      if (s.indexOf(",") !== -1 || s.indexOf('"') !== -1 || s.indexOf("\n") !== -1) {
        return '"' + s.replace(/"/g, '""') + '"';
      }
      return s;
    }).join(",");
  });
  return lines.join("\n");
}
