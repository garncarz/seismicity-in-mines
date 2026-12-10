const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const {webcrypto} = require("crypto");

const root = path.join(__dirname, "../app");
const html = fs.readFileSync(path.join(root, "templates/editor.html"), "utf8");
const source = fs.readFileSync(path.join(root, "static/editor.js"), "utf8")
  .replace(/\nstart\(\);\s*$/, "\n");
const elements = new Map();
function element() {
  return {
    listeners: {}, children: [], classList: {add() {}, remove() {}, toggle() {}},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    setAttribute() {},
    click() { this.listeners.click(); },
    getContext() { return {}; },
    getBoundingClientRect() { return {left: 0, top: 0}; },
    setPointerCapture() {},
    replaceChildren(...children) { this.children = children; },
    append(...children) { this.children.push(...children); },
    querySelectorAll() { return this.children.map(row => row.children[2]); },
  };
}
for (const match of html.matchAll(/id="([^"]+)"/g)) {
  elements.set(match[1], element());
}
const canvas = elements.get("canvas");
const windowListeners = {};
const requests = [];
let confirmed = true;
const context = {
  document: {
    body: {dataset: {fileId: "1", page: "1"}},
    getElementById: id => elements.get(id) || null,
    createElement: element,
    createElementNS: element,
  },
  window: {
    addEventListener: (name, callback) => { windowListeners[name] = callback; },
    devicePixelRatio: 1,
    confirm: () => confirmed,
  },
  requestAnimationFrame() {},
  crypto: webcrypto,
  fetch: async (url, options) => {
    requests.push({url, body: JSON.parse(options.body)});
    return {ok: true, json: async () => ({revision: 2})};
  },
};
vm.createContext(context);
vm.runInContext(source, context);
vm.runInContext("work = {id: 'work', width: 200, height: 200, revision: 1}; busy = false; zoom = 1", context);

function pointer(name, x, y, button = 0) {
  canvas.listeners[name]({pointerId: 1, button, clientX: x, clientY: y, preventDefault() {}});
}

(async () => {
  pointer("pointerdown", 10, 10);
  pointer("pointermove", 90, 90);
  pointer("pointerup", 90, 90);
  assert.strictEqual(vm.runInContext("shapes.length", context), 1);
  assert.strictEqual(elements.get("delete-area").disabled, false);

  elements.get("delete-area").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 0);
  elements.get("undo").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 1);
  elements.get("redo").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 0);
  await context.save();
  assert.strictEqual(requests.length, 1);
  assert.strictEqual(requests[0].url, "/api/annotations/work/shapes");
  assert.strictEqual(requests[0].body.shapes.length, 0);

  windowListeners.keydown({target: {tagName: "CANVAS"}, key: " ", code: "Space", preventDefault() {}});
  pointer("pointerdown", 30, 30);
  pointer("pointermove", 45, 50);
  pointer("pointerup", 45, 50);
  assert.strictEqual(vm.runInContext("offsetX", context), 15);
  assert.strictEqual(vm.runInContext("offsetY", context), 20);
  assert.strictEqual(vm.runInContext("shapes.length", context), 0);

  windowListeners.keyup({code: "Space"});
  vm.runInContext("savedTiles.add('0,0')", context);
  pointer("pointerdown", 30, 30);
  pointer("pointermove", 90, 90);
  pointer("pointerup", 90, 90);
  confirmed = false;
  elements.get("clear").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 1);
  assert.strictEqual(vm.runInContext("masksCleared", context), false);
  confirmed = true;
  elements.get("clear").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 0);
  assert.strictEqual(vm.runInContext("masksCleared", context), true);
  elements.get("undo").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 1);
  assert.strictEqual(vm.runInContext("masksCleared", context), false);
  elements.get("redo").listeners.click();
  assert.strictEqual(vm.runInContext("shapes.length", context), 0);
  assert.strictEqual(vm.runInContext("masksCleared", context), true);
  await context.save();
  assert.strictEqual(requests[1].body.clear_masks, true);
  assert.strictEqual(vm.runInContext("savedTiles.size + undoStack.length + redoStack.length", context), 0);
  assert.strictEqual(vm.runInContext("masksCleared", context), false);

  vm.runInContext(`palette = [
    {id: 1, name: "Coal", color: "#111111"},
    {id: 2, name: "Conglomerate", color: "#222222"},
    {id: 3, name: "Sandstone", color: "#333333"},
    {id: 4, name: "Siltstone", color: "#444444"},
    {id: 5, name: "Claystone", color: "#555555"},
  ]; renderPalette()`, context);
  const czechNames = ["uhlí", "slepenec, konglomerát", "pískovec", "prachovec, aleurolit", "jílovec"];
  for (const [index, name] of czechNames.entries()) {
    const row = elements.get("palette").children[index];
    assert(row.title.includes(name));
    assert(row.children[1].children[0].textContent.includes(name));
  }
  pointer("pointerdown", 30, 30);
  pointer("pointermove", 70, 70);
  pointer("pointerup", 70, 70);
  elements.get("palette").children[2].children[2].click();
  assert.strictEqual(vm.runInContext("shapes[0].class_id", context), 1);
  assert.strictEqual(elements.get("apply-class").disabled, false);
  pointer("pointerdown", 120, 120);
  pointer("pointermove", 170, 170);
  pointer("pointerup", 170, 170);
  assert.deepStrictEqual(Array.from(vm.runInContext("shapes.map(shape => shape.class_id)", context)), [1, 3]);
  assert.strictEqual(elements.get("apply-class").disabled, true);

  pointer("pointerdown", 45, 45);
  pointer("pointerup", 45, 45);
  assert.strictEqual(vm.runInContext("selectedClass", context), 3);
  elements.get("apply-class").listeners.click();
  assert.strictEqual(vm.runInContext("shapes[0].class_id", context), 3);
  elements.get("undo").listeners.click();
  assert.strictEqual(vm.runInContext("shapes[0].class_id", context), 1);
  windowListeners.keydown({target: {tagName: "CANVAS"}, key: "2", code: "Digit2", preventDefault() {}});
  assert.strictEqual(vm.runInContext("selectedClass", context), 2);
  assert.strictEqual(vm.runInContext("shapes[0].class_id", context), 1);

  vm.runInContext(`offsetX = 0; offsetY = 0; zoom = 1;
    shapes = [{id: "narrow", class_id: 1, points: [[40,20],[52,20],[52,80],[40,80]]}];
    selectedShapeId = "narrow";`, context);
  pointer("pointerdown", 46, 20);
  pointer("pointermove", 56, 30);
  pointer("pointerup", 56, 30);
  assert.deepStrictEqual(JSON.parse(vm.runInContext("JSON.stringify(shapes[0].points)", context)),
    [[40,30],[52,30],[52,80],[40,80]], "top handle resizes rather than moving one corner or sliding sideways");

  vm.runInContext(`shapes = [{id: "short", class_id: 1, points: [[40,20],[100,20],[100,32],[40,32]]}];
    selectedShapeId = "short";`, context);
  pointer("pointerdown", 100, 26);
  pointer("pointermove", 110, 36);
  pointer("pointerup", 110, 36);
  assert.deepStrictEqual(JSON.parse(vm.runInContext("JSON.stringify(shapes[0].points)", context)),
    [[40,20],[110,20],[110,32],[40,32]], "right handle resizes without moving the whole area");

  vm.runInContext(`shapes = [
    {id: "first", class_id: 1, points: [[20,20],[80,20],[80,80],[20,80]]},
    {id: "second", class_id: 2, points: [[100,100],[160,100],[160,160],[100,160]]}
  ]; selectedShapeId = "first";`, context);
  pointer("pointerdown", 130, 102);
  pointer("pointermove", 130, 90);
  pointer("pointerup", 130, 90);
  assert.deepStrictEqual(JSON.parse(vm.runInContext("JSON.stringify(shapes[1].points)", context)),
    [[100,88],[160,88],[160,160],[100,160]], "dragging an unselected area's edge resizes it");

  vm.runInContext(`shapes = [{id: "tilted", class_id: 1, points: [[20,20],[80,50],[60,90],[0,60]]}];
    selectedShapeId = "tilted";`, context);
  pointer("pointerdown", 50, 35);
  pointer("pointermove", 60, 40);
  assert.deepStrictEqual(JSON.parse(vm.runInContext("JSON.stringify(shapes[0].points)", context)),
    [[20,20],[80,50],[60,90],[0,60]], "dragging along a tilted edge does not slide it");
  pointer("pointermove", 45, 45);
  pointer("pointerup", 45, 45);
  const tilted = JSON.parse(vm.runInContext("JSON.stringify(shapes[0].points)", context));
  assert(Math.abs(tilted[0][0] - 15) < 1e-9 && Math.abs(tilted[0][1] - 30) < 1e-9);
  assert(Math.abs(tilted[1][0] - 75) < 1e-9 && Math.abs(tilted[1][1] - 60) < 1e-9);
  assert.deepStrictEqual(tilted.slice(2), [[60,90],[0,60]]);

  vm.runInContext(`shapes = [{id: "boundary", class_id: 1, points: [[0,20],[60,20],[60,80],[0,80]]}];
    selectedShapeId = "boundary";`, context);
  pointer("pointerdown", -5, 50);
  pointer("pointermove", -5, 55);
  assert.deepStrictEqual(JSON.parse(vm.runInContext("JSON.stringify(shapes[0].points)", context)),
    [[0,20],[60,20],[60,80],[0,80]], "an outside handle does not jump at the image boundary");
  pointer("pointermove", 10, 55);
  pointer("pointerup", 10, 55);
  assert.deepStrictEqual(JSON.parse(vm.runInContext("JSON.stringify(shapes[0].points)", context)),
    [[15,20],[60,20],[60,80],[15,80]]);
})().catch(error => { console.error(error); process.exitCode = 1; });
