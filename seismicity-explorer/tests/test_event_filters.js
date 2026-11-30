const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const source = fs.readFileSync(
  process.argv[2] || path.join(__dirname, "../app/static/app.js"), "utf8",
);
const start = source.indexOf("function exportEventsToCsv()");
const end = source.indexOf("function populatePanelSelect(", start);
if (start < 0 || end < 0) throw new Error("Event filter functions not found");

const panelSelect = { value: "1" };
const elements = {
  "#period": { value: "all" },
  "#min-energy": { value: "" },
  "#min-magnitude": { value: "" },
  "#event-count": { textContent: "" },
};
const pending = [];
const drawn = [];
const downloads = [];
const notices = [];
const context = {
  panelSelect,
  $: (selector) => elements[selector],
  URLSearchParams,
  requestJson: (url) => new Promise((resolve) => pending.push({ url, resolve })),
  clearNotice() {},
  showNotice: (message) => notices.push(message),
  drawEvents: (events) => drawn.push(events),
  updateStatistics() {},
  updateMiningPeriodInfo() {},
  formatNumber: (value) => String(value),
  Blob: function(parts) { this.content = parts.join(""); },
  URL: {
    createObjectURL(blob) { downloads.push(blob.content); return "blob:test"; },
    revokeObjectURL() {},
  },
  document: {
    createElement() { return { click() {} }; },
    body: { appendChild() {}, removeChild() {} },
  },
};
vm.createContext(context);
vm.runInContext(
  'let panels = [{id: 1, identifier: "A"}, {id: 2, identifier: "B"}];' +
  "let currentEvents = []; let eventRequest = 0;\n" + source.slice(start, end),
  context,
);

function complete(index, events) {
  pending[index].resolve({ events, returned: events.length, truncated: false });
  pending[index + 1].resolve({ count: events.length });
}

(async () => {
  const first = context.applyFilters();
  panelSelect.value = "2";
  const second = context.applyFilters();
  const selected = [{ id: 2, datetime: '2021,"quoted"', magnitude: null, energy: 0, z_m: 3, latitude: 4, longitude: 5 }];
  complete(2, selected);
  await second;
  complete(0, [{ id: 1 }]);
  await first;
  assert.strictEqual(drawn.length, 1, "an older request must not overwrite the selected panel");
  assert.strictEqual(drawn[0][0].id, 2);

  context.exportEventsToCsv();
  assert.strictEqual(downloads.length, 1);
  assert.strictEqual(
    downloads[0],
    'ID,DateTime,Magnitude,Energy,Z (m),Latitude,Longitude\n2,"2021,""quoted""",,0,3,4,5',
  );

  const third = context.applyFilters();
  context.exportEventsToCsv();
  assert.strictEqual(downloads.length, 1, "stale events must not be exported while a new selection loads");
  assert.ok(notices[notices.length - 1].includes("No events to export"));
  complete(4, []);
  await third;
  console.log("Event filtering and CSV behavior passed.");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
