const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/editor.js"), "utf8");
const start = source.indexOf("function imageTile(");
const end = source.indexOf("async function ensureMask(", start);
assert(start >= 0 && end > start);
let calls = 0, draws = 0;
const context = {
  keyOf: (x, y) => `${x},${y}`,
  loadImage: async url => { calls++; return {url}; },
  requestDraw: () => { draws++; },
  message: error => { throw new Error(error); },
};
vm.createContext(context);
vm.runInContext(`const images = new Map(), predictionImages = new Map(); let work = {id: "work"};
  ${source.slice(start, end)}`, context);

(async () => {
  assert.strictEqual(context.predictionImage("job", "overview"), null);
  await new Promise(resolve => setImmediate(resolve));
  assert.strictEqual(context.predictionImage("job", "overview").url, "/api/ml/predictions/job/overview");
  assert.strictEqual(calls, 1);
  assert.strictEqual(draws, 1);
})().catch(error => { console.error(error); process.exitCode = 1; });
