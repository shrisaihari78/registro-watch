// Paste into Extensions > Apps Script of your Google Sheet, then Deploy > New deployment > Web app
// (Execute as: Me, Who has access: Anyone). Copy the Web app URL and send it to the bot.
function doPost(e) {
  var data = JSON.parse(e.postData.contents);
  var sh = SpreadsheetApp.getActiveSpreadsheet().getSheetByName('Timetable') ||
           SpreadsheetApp.getActiveSpreadsheet().insertSheet('Timetable');
  sh.clearContents();
  var rows = data.rows;
  sh.getRange(1, 1, rows.length, rows[0].length).setValues(rows);
  sh.getRange(1, 1, 1, rows[0].length).setFontWeight('bold');
  sh.setFrozenRows(1);
  sh.getRange(1, 1).setNote('Updated ' + data.updated);
  return ContentService.createTextOutput('ok');
}
