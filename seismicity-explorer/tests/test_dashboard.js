const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const source = fs.readFileSync(
  process.argv[2] || path.join(__dirname, "../app/static/app.js"), "utf8",
);

function functionSource(start, end) {
  const first = source.indexOf(start);
  const last = source.indexOf(end, first);
  if (first < 0 || last < 0) throw new Error(`Could not find ${start}`);
  return source.slice(first, last);
}

function element(value = "") {
  return {
    value,
    textContent: "",
    checked: true,
    children: [],
    replaceChildren() { this.children = []; },
    append(child) { this.children.push(child); },
  };
}

const elements = {
  "#dashboard-panel-title": element(),
  "#panel-summary": element(),
  "#event-count": element(),
  "#chart-empty": element(),
  "#mining-period-info": { style: {}, textContent: "" },
  "#period": element("mining"),
};
const panelSelect = element();
const seamSelect = element();
const requests = [];
const context = {
  panelSelect,
  seamSelect,
  showPanelOutlines: element(),
  document: { createElement: () => element() },
  $: (selector) => elements[selector],
  requestJson: async () => [
    { id: 1, identifier: "A", seam: "Seam A", buffer_m: 100, mining_start: "2020-01-01", mining_end: "2020-12-31" },
    { id: 2, identifier: "Other", seam: "Seam B", buffer_m: 100, mining_start: "2021-01-01" },
  ],
  fitPanel: () => {},
  eventLayer: { clearLayers() {} },
  applyFilters: () => requests.push("events"),
  updateStatistics: () => {},
  formatNumber: (value) => String(value),
};
vm.createContext(context);
vm.runInContext(
  "let panels = []; let currentEvents = []; let eventRequest = 0;\n" +
  functionSource("function panelsForSelectedSeam()", "function selectPanelById(") +
  functionSource("function updateSeamOptions()", "function fitPanel(") +
  functionSource("function updateMiningPeriodInfo()", "function exportEventsToCsv()") +
  functionSource("function populatePanelSelect(", "async function previewPanel("),
  context,
);

(async () => {
  await context.loadPanels();
  assert.strictEqual(seamSelect.value, "", "startup must show all seams");
  assert.strictEqual(panelSelect.value, "", "startup must not select a panel");
  assert.strictEqual(elements["#dashboard-panel-title"].textContent, "All seams / Choose a panel");
  assert.strictEqual(requests.length, 0, "startup must not fetch events for a panel");
  assert.strictEqual(panelSelect.children.length, 3, "both panels must remain selectable");

  panelSelect.value = "2";
  context.selectPanel();
  assert.strictEqual(elements["#dashboard-panel-title"].textContent, "Panel Other");
  assert.strictEqual(elements["#mining-period-info"].textContent, "Mining period: 2021-01-01 to not set");
  assert.strictEqual(elements["#mining-period-info"].style.display, "block");
  assert.strictEqual(requests.length, 1);

  vm.runInContext("currentEvents = [{id: 2}]", context);
  panelSelect.value = "";
  context.selectPanel();
  assert.strictEqual(elements["#dashboard-panel-title"].textContent, "All seams / Choose a panel");
  assert.strictEqual(elements["#mining-period-info"].style.display, "none");
  assert.strictEqual(vm.runInContext("currentEvents.length", context), 0);

  await context.loadPanels(1);
  assert.strictEqual(seamSelect.value, "Seam A");
  assert.strictEqual(panelSelect.value, "1");
  assert.strictEqual(elements["#dashboard-panel-title"].textContent, "Panel A");
  assert.strictEqual(elements["#mining-period-info"].textContent, "Mining period: 2020-01-01 to 2020-12-31");
  elements["#period"].value = "all";
  context.updateMiningPeriodInfo();
  assert.strictEqual(elements["#mining-period-info"].style.display, "none");

  const styles = [];
  const fitted = [];
  const shown = [];
  const bounds = () => ({
    values: [],
    extend(value) { this.values.push(value); },
    isValid() { return this.values.length > 0; },
    pad() { return this; },
  });
  context.L = {
    latLngBounds: bounds,
    geoJSON: (geometry, options) => {
      styles.push(options.style);
      return { getBounds: () => geometry };
    },
  };
  context.panelBoundaryLayer = (panel, style) => {
    styles.push(style);
    return { getBounds: () => panel.id };
  };
  context.panelLayer = {
    clearLayers() { shown.length = 0; },
    addLayer(layer) { shown.push(layer); },
    getBounds: bounds,
  };
  context.map = { fitBounds: (value) => fitted.push([...value.values]) };
  vm.runInContext(functionSource("function fitPanel(", "function addEventPopup("), context);
  vm.runInContext(`panels = [
    {id: 1, seam: "A", exclude_from_processing: false},
    {id: 2, seam: "A", exclude_from_processing: true}
  ]`, context);
  seamSelect.value = "";
  context.fitPanel(null);
  assert.strictEqual(shown.length, 2, "excluded panels remain visible");
  assert(styles[1].opacity < styles[0].opacity, "excluded outline must be lighter");
  assert.deepStrictEqual(fitted[0], [1], "excluded panels must not affect overview bounds");
  vm.runInContext("panels[0].exclude_from_processing = true", context);
  context.fitPanel(null);
  assert.strictEqual(fitted.length, 1, "all-excluded overview must retain the current view");

  const editorElements = {};
  for (const selector of [
    "#panel-management", "#panel-identifier", "#panel-seam", "#panel-start", "#panel-end",
    "#panel-start-picker", "#panel-end-picker", "#panel-buffer", "#panel-exclude",
    "#panel-points", "#save-panel", "#cancel-edit",
  ]) {
    editorElements[selector] = element();
    editorElements[selector].classList = { add() {}, remove() {} };
  }
  const savedRequests = [];
  const editorContext = {
    $: (selector) => editorElements[selector],
    panelSelect: { value: "2" },
    previewLayer: { clearLayers() {} },
    addPanelPoint() {},
    buildPanelDescription: () => "description",
    previewPanel: async () => {},
    clearNotice() {},
    showNotice: (message) => { throw new Error(message); },
    loadPanels: async () => {},
    requestJson: async (url, options) => {
      if (!options) return {
        id: 2, identifier: "Excluded", description: "original", vertices: [],
        exclude_from_processing: true,
      };
      savedRequests.push({ url, options, body: JSON.parse(options.body) });
      return { id: 2 };
    },
  };
  vm.createContext(editorContext);
  vm.runInContext(
    "let editingId = null, originalDescription = null, previewDescription = null;\n" +
    functionSource("function clearEditor()", "async function deletePanel()"),
    editorContext,
  );
  await editorContext.editPanel();
  assert.strictEqual(editorElements["#panel-exclude"].checked, true, "editor loads exclusion");
  await editorContext.savePanel();
  assert.strictEqual(savedRequests[0].body.exclude_from_processing, true, "editor saves exclusion");
  assert.strictEqual(editorElements["#panel-exclude"].checked, false, "new editor resets exclusion");
  console.log("Dashboard startup and selection behavior passed.");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
