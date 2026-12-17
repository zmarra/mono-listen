// MonoListen feedback Sheet: receives rows from the server and appends them.
// Paste into the Sheet's Extensions > Apps Script, then Deploy > New deployment >
// Web app, Execute as: Me, Who has access: Anyone. Put the web app URL in the
// server's .env as MONOLISTEN_FEEDBACK_URL and restart the server.

const HEADERS = ["#", "Time", "Person", "Type", "App version", "Episode", "At", "Message", "Status", "Notes"];

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const sheet = SpreadsheetApp.getActiveSpreadsheet().getSheets()[0];
    if (sheet.getLastRow() === 0) sheet.appendRow(HEADERS);
    const last = sheet.getLastRow();
    const seen = new Set(last > 1 ? sheet.getRange(2, 1, last - 1, 1).getValues().map(r => String(r[0])) : []);
    const rows = JSON.parse(e.postData.contents).rows || [];
    let added = 0;
    rows.forEach(r => {
      if (seen.has(String(r.id))) return; // already here (a retry after a lost reply)
      sheet.appendRow([r.id, r.time, text(r.person), r.type, text(r.app_version), text(r.episode), r.at ? "'" + r.at : "", text(r.message), "New", ""]);
      added++;
    });
    return json({ ok: true, added: added });
  } catch (err) {
    return json({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

// Plain text only: a message starting with "=" must not run as a formula.
function text(v) {
  const s = String(v == null ? "" : v);
  return /^[=+\-@]/.test(s) ? "'" + s : s;
}

function json(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
