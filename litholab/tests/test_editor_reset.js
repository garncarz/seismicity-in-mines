const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/editor.js"), "utf8");
const start = source.indexOf("async function resetPage()");
const end = source.indexOf('canvas.addEventListener("pointerdown"', start);
assert(start >= 0 && end > start, "resetPage must be present in the editor");

let confirmed = false, calls = 0, shouldFail = false, lastMessage = "";
const context = {
  window: {confirm: () => confirmed},
  api: async () => {
    calls++;
    if (shouldFail) throw new Error("offline");
    return {
      work: {id: "working", revision: 4},
      palette: [{id: 1, color: "#123456"}],
      shapes: [{id: "saved"}],
      tiles: [[2, 3]],
    };
  },
  keyOf: (x, y) => `${x},${y}`,
  setState() {},
  renderPalette() {},
  requestDraw() {},
  message: text => { lastMessage = text; },
};
vm.createContext(context);
vm.runInContext(`
  let busy = false, work = {id: "working", revision: 3}, palette = [], shapes = [{id: "edited"}];
  let savedTiles = new Set(), selectedShapeId = "edited", masks = new Map([["1,1", {}]]), predictionImages = new Map();
  let shapesDirty = true, masksCleared = true, undoStack = [1], redoStack = [2];
  ${source.slice(start, end)}
`, context);

(async () => {
  await context.resetPage();
  assert.strictEqual(calls, 0, "cancel must not load or discard anything");
  assert.strictEqual(vm.runInContext("shapes[0].id", context), "edited");
  assert.strictEqual(vm.runInContext("shapesDirty", context), true);

  confirmed = true;
  shouldFail = true;
  await context.resetPage();
  assert.match(lastMessage, /unsaved annotations are still open/);
  assert.strictEqual(vm.runInContext("shapes[0].id", context), "edited");
  assert.strictEqual(vm.runInContext("masks.size", context), 1);
  assert.strictEqual(vm.runInContext("busy", context), false);

  shouldFail = false;
  await context.resetPage();
  assert.strictEqual(vm.runInContext("work.revision", context), 4);
  assert.strictEqual(vm.runInContext("shapes[0].id", context), "saved");
  assert.strictEqual(vm.runInContext("savedTiles.has('2,3')", context), true);
  assert.strictEqual(vm.runInContext("palette[0].color", context), "#123456");
  assert.strictEqual(vm.runInContext("masks.size + undoStack.length + redoStack.length", context), 0);
  assert.strictEqual(vm.runInContext("shapesDirty", context), false);
  assert.strictEqual(vm.runInContext("masksCleared", context), false);
  assert.strictEqual(vm.runInContext("selectedShapeId", context), null);
  assert.strictEqual(vm.runInContext("busy", context), false);
})().catch(error => { console.error(error); process.exitCode = 1; });
