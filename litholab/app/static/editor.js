"use strict";

const $ = id => document.getElementById(id);
const canvas = $("canvas"), wrap = $("canvas-wrap"), ctx = canvas.getContext("2d");
const fileId = Number(document.body.dataset.fileId), pageNumber = Number(document.body.dataset.page);
let work, tileSize, palette = [], overview, zoom = 1, fitZoom = 1, offsetX = 0, offsetY = 0;
let selectedClass = 1, opacity = 0.55, space = false, busy = true;
let pointer = null, scheduled = false, savedTiles = new Set();
let shapes = [], selectedShapeId = null, shapesDirty = false, masksCleared = false;
const masks = new Map(), images = new Map(), undoStack = [], redoStack = [];
const predictionImages = new Map();
let workerOnline = false, requestedPrediction = null;
const patterns = {
  1: ["coal", "Coal, FGDC pattern 658", "uhlí"],
  2: ["conglomerate", "Conglomerate, based on FGDC pattern 601", "slepenec, konglomerát"],
  3: ["sandstone", "Sandstone, based on FGDC pattern 607", "pískovec"],
  4: ["siltstone", "Siltstone, based on FGDC pattern 616", "prachovec, aleurolit"],
  5: ["claystone", "Clay or clay shale pattern 620, used as a claystone proxy", "jílovec"],
};
const keyOf = (x, y) => `${x},${y}`;
const coordsOf = key => key.split(",").map(Number);

function message(text, success = false) {
  $("editor-message").textContent = text;
  $("editor-message").classList.toggle("success", success);
}
async function api(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const text = await response.text();
    let detail;
    try { detail = JSON.parse(text).error; } catch (_) {
      detail = new DOMParser().parseFromString(text, "text/html").querySelector("p")?.textContent;
    }
    throw new Error(detail || response.statusText);
  }
  return response.json();
}
const jsonOptions = (method, body) => ({method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
function loadImage(url) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("Could not load a working image tile."));
    image.src = url;
  });
}
function setState() {
  const unsaved = shapesDirty;
  $("save-state").textContent = busy ? "Working…" : unsaved ? "Unsaved changes" : work?.revision ? "Saved" : "No annotations saved yet";
  $("save").disabled = busy || !unsaved;
  $("reset").disabled = busy || !unsaved;
  $("clear").disabled = busy || (!shapes.length && (!savedTiles.size || masksCleared));
  $("undo").disabled = busy || !undoStack.length;
  $("redo").disabled = busy || !redoStack.length;
  $("delete-area").disabled = busy || !selectedShapeId;
  const selected = shapes.find(shape => shape.id === selectedShapeId);
  $("apply-class").disabled = busy || !selected || selected.class_id === selectedClass;
  $("predict-page").disabled = busy || !workerOnline || !$("prediction-model").value;
}
function requestDraw() {
  if (!scheduled) {
    scheduled = true;
    requestAnimationFrame(() => {scheduled = false; draw();});
  }
}
function resize() {
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(wrap.clientWidth * dpr);
  canvas.height = Math.round(wrap.clientHeight * dpr);
  requestDraw();
}
function fit() {
  if (!work) return;
  fitZoom = Math.min(wrap.clientWidth / work.width, wrap.clientHeight / work.height);
  zoom = fitZoom;
  offsetX = (wrap.clientWidth - work.width * zoom) / 2;
  offsetY = (wrap.clientHeight - work.height * zoom) / 2;
  requestDraw();
}
function changeZoom(factor, x = wrap.clientWidth / 2, y = wrap.clientHeight / 2) {
  if (!work) return;
  const next = Math.max(fitZoom * 0.5, Math.min(8, zoom * factor));
  offsetX = x - (x - offsetX) * next / zoom;
  offsetY = y - (y - offsetY) * next / zoom;
  zoom = next;
  requestDraw();
}
function visibleBounds() {
  return {
    left: Math.max(0, -offsetX / zoom), top: Math.max(0, -offsetY / zoom),
    right: Math.min(work.width, (wrap.clientWidth - offsetX) / zoom),
    bottom: Math.min(work.height, (wrap.clientHeight - offsetY) / zoom),
  };
}
function imageTile(x, y) {
  const key = keyOf(x, y);
  if (!images.has(key)) {
    const entry = {image: null};
    images.set(key, entry);
    loadImage(`/api/annotations/${work.id}/image/${x}/${y}`).then(image => {
      entry.image = image; requestDraw();
    }).catch(error => message(error.message));
  }
  return images.get(key).image;
}
function predictionImage(job, name) {
  const key = `${job}/${name}`;
  if (!predictionImages.has(key)) {
    const entry = {image: null};
    predictionImages.set(key, entry);
    loadImage(`/api/ml/predictions/${job}/${name}`).then(image => {
      entry.image = image; requestDraw();
    }).catch(error => message(`Could not load prediction: ${error.message}`));
  }
  return predictionImages.get(key).image;
}
async function ensureMask(x, y) {
  const key = keyOf(x, y);
  if (!masks.has(key)) masks.set(key, {data: new Uint8Array(tileSize * tileSize), overlay: null, loaded: false, promise: null});
  const tile = masks.get(key);
  if (tile.loaded) return tile;
  if (!tile.promise) {
    tile.promise = (async () => {
      if (savedTiles.has(key)) {
        const image = await loadImage(`/api/annotations/${work.id}/mask/${x}/${y}`);
        const offscreen = document.createElement("canvas");
        offscreen.width = offscreen.height = tileSize;
        const context = offscreen.getContext("2d", {willReadFrequently: true});
        context.drawImage(image, 0, 0);
        const pixels = context.getImageData(0, 0, tileSize, tileSize).data;
        for (let i = 0; i < tile.data.length; i++) tile.data[i] = pixels[i * 4];
      }
      tile.loaded = true;
      requestDraw();
      return tile;
    })();
  }
  return tile.promise;
}
function overlayFor(tile) {
  if (tile.overlay) return tile.overlay;
  const overlay = document.createElement("canvas");
  overlay.width = overlay.height = tileSize;
  const context = overlay.getContext("2d");
  const image = context.createImageData(tileSize, tileSize);
  const colors = palette.map(entry => [
    parseInt(entry.color.slice(1, 3), 16), parseInt(entry.color.slice(3, 5), 16), parseInt(entry.color.slice(5, 7), 16),
  ]);
  for (let i = 0; i < tile.data.length; i++) {
    const value = tile.data[i];
    if (!value) continue;
    const color = colors[value - 1], index = i * 4;
    image.data[index] = color[0]; image.data[index + 1] = color[1];
    image.data[index + 2] = color[2]; image.data[index + 3] = 255;
  }
  context.putImageData(image, 0, 0);
  tile.overlay = overlay;
  return overlay;
}
function draw() {
  const dpr = window.devicePixelRatio || 1;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, wrap.clientWidth, wrap.clientHeight);
  if (!work || !overview) return;
  const bounds = visibleBounds();
  ctx.save();
  ctx.translate(offsetX, offsetY); ctx.scale(zoom, zoom);
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, work.width, work.height);
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(overview, 0, 0, work.width, work.height);
  if (zoom >= 0.18 && bounds.right > bounds.left && bounds.bottom > bounds.top) {
    const active = new Set();
    for (let y = Math.floor(bounds.top / tileSize); y <= Math.floor((bounds.bottom - 1) / tileSize); y++) {
      for (let x = Math.floor(bounds.left / tileSize); x <= Math.floor((bounds.right - 1) / tileSize); x++) {
        const key = keyOf(x, y); active.add(key);
        const image = imageTile(x, y);
        if (image) ctx.drawImage(image, x * tileSize, y * tileSize);
      }
    }
    if (images.size > 120) {
      for (const key of images.keys()) {
        if (!active.has(key)) images.delete(key);
        if (images.size <= 120) break;
      }
    }
  }
  ctx.globalAlpha = opacity;
  ctx.imageSmoothingEnabled = false;
  const prediction = $("prediction-select").value;
  if (prediction) {
    if (zoom < 0.18) {
      const image = predictionImage(prediction, "overview");
      if (image) ctx.drawImage(image, 0, 0, work.width, work.height);
    } else if (bounds.right > bounds.left && bounds.bottom > bounds.top) {
      const active = new Set();
      for (let y = Math.floor(bounds.top / tileSize); y <= Math.floor((bounds.bottom - 1) / tileSize); y++) {
        for (let x = Math.floor(bounds.left / tileSize); x <= Math.floor((bounds.right - 1) / tileSize); x++) {
          const name = `${x}/${y}`; active.add(`${prediction}/${name}`);
          const image = predictionImage(prediction, name);
          if (image) ctx.drawImage(image, x * tileSize, y * tileSize);
        }
      }
      if (predictionImages.size > 120) {
        for (const key of predictionImages.keys()) {
          if (!active.has(key)) predictionImages.delete(key);
          if (predictionImages.size <= 120) break;
        }
      }
    }
  }
  const visibleMasks = masksCleared ? new Set() : new Set([...savedTiles, ...masks.keys()]);
  for (const key of visibleMasks) {
    const [x, y] = coordsOf(key), left = x * tileSize, top = y * tileSize;
    if (left >= bounds.right || left + tileSize <= bounds.left || top >= bounds.bottom || top + tileSize <= bounds.top) continue;
    const tile = masks.get(key);
    if (tile?.loaded) ctx.drawImage(overlayFor(tile), left, top);
    else if (!tile?.promise) ensureMask(x, y).catch(error => message(`Could not load mask: ${error.message}`));
  }
  for (const shape of shapes) {
    const color = palette[shape.class_id - 1].color;
    ctx.beginPath();
    shape.points.forEach(([x, y], i) => {if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);});
    ctx.closePath();
    ctx.fillStyle = color; ctx.globalAlpha = opacity; ctx.fill();
    ctx.globalAlpha = 1; ctx.strokeStyle = color; ctx.lineWidth = (shape.id === selectedShapeId ? 2.5 : 1.5) / zoom;
    ctx.stroke();
  }
  ctx.restore();
  const selected = shapes.find(shape => shape.id === selectedShapeId);
  if (selected) drawHandles(selected);
  $("zoom-value").textContent = `${Math.round(zoom * 100)}%`;
}
function drawHandles(shape) {
  const points = shape.points.map(([x, y]) => [offsetX + x * zoom, offsetY + y * zoom]);
  ctx.save();
  for (let i = 0; i < 4; i++) {
    const [x, y] = points[i], [nx, ny] = points[(i + 1) % 4];
    ctx.beginPath(); ctx.arc(x, y, 5, 0, Math.PI * 2);
    ctx.fillStyle = "white"; ctx.fill(); ctx.strokeStyle = "#245c46"; ctx.lineWidth = 2; ctx.stroke();
    const mx = (x + nx) / 2, my = (y + ny) / 2;
    const angle = Math.atan2(ny - y, nx - x) + Math.PI / 2;
    ctx.save(); ctx.translate(mx, my); ctx.rotate(angle);
    ctx.beginPath(); ctx.arc(0, 0, 10, 0, Math.PI * 2);
    ctx.fillStyle = "white"; ctx.fill(); ctx.strokeStyle = "#245c46"; ctx.lineWidth = 1.5; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(-6, 0); ctx.lineTo(6, 0);
    ctx.moveTo(-6, 0); ctx.lineTo(-3, -3); ctx.moveTo(-6, 0); ctx.lineTo(-3, 3);
    ctx.moveTo(6, 0); ctx.lineTo(3, -3); ctx.moveTo(6, 0); ctx.lineTo(3, 3); ctx.stroke();
    ctx.restore();
  }
  ctx.restore();
}
function renderPalette() {
  $("palette").replaceChildren();
  for (const entry of palette) {
    const row = document.createElement("div");
    row.className = `class-row${entry.id === selectedClass ? " active" : ""}`;
    row.title = `${entry.name} — ${patterns[entry.id][2]}`;
    const color = document.createElement("input");
    color.type = "color"; color.value = entry.color; color.setAttribute("aria-label", `${entry.name} color`);
    color.addEventListener("change", async () => {
      const colors = Object.fromEntries(palette.map(item => [item.id, item.id === entry.id ? color.value : item.color]));
      color.disabled = true;
      try {
        const result = await api("/api/annotations/palette", jsonOptions("PUT", colors));
        palette = result.palette;
        for (const tile of masks.values()) tile.overlay = null;
        predictionImages.clear();
        renderPalette(); requestDraw(); message("");
      } catch (error) {color.value = entry.color; message(`Could not save palette: ${error.message}`);}
      finally {color.disabled = false;}
    });
    const symbol = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    symbol.classList.add("lithology-symbol");
    symbol.setAttribute("viewBox", "0 0 32 24");
    symbol.setAttribute("role", "img");
    symbol.setAttribute("aria-label", patterns[entry.id][1]);
    const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
    title.textContent = `${patterns[entry.id][1]} — ${patterns[entry.id][2]}`;
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `/static/lithology-patterns.svg#${patterns[entry.id][0]}`);
    symbol.append(title, use);
    const select = document.createElement("button");
    select.type = "button"; select.textContent = entry.name;
    select.setAttribute("aria-pressed", String(entry.id === selectedClass));
    select.setAttribute("aria-description", `Czech: ${patterns[entry.id][2]}`);
    select.addEventListener("click", () => {
      if (busy) return;
      selectedClass = entry.id;
      renderPalette(); setState();
    });
    const number = document.createElement("small"); number.textContent = String(entry.id);
    row.append(color, symbol, select, number); $("palette").append(row);
  }
}
function copyShapes() {
  return shapes.map(shape => ({id: shape.id, class_id: shape.class_id, points: shape.points.map(point => [...point])}));
}
function recordShapeChange(before, beforeMasksCleared = masksCleared) {
  const after = copyShapes();
  if (JSON.stringify(before) === JSON.stringify(after) && beforeMasksCleared === masksCleared) return;
  undoStack.push({before, after, beforeMasksCleared, afterMasksCleared: masksCleared});
  if (undoStack.length > 20) undoStack.shift();
  redoStack.length = 0; shapesDirty = true; setState(); requestDraw();
}
function validShape(points) {
  const crosses = points.map((a, i) => {
    const b = points[(i + 1) % 4], c = points[(i + 2) % 4];
    return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]);
  });
  return crosses.every(cross => cross > 1e-6) || crosses.every(cross => cross < -1e-6);
}
function insideShape(point, shape) {
  let inside = false;
  for (let i = 0, j = 3; i < 4; j = i++) {
    const a = shape.points[i], b = shape.points[j];
    if ((a[1] > point.y) !== (b[1] > point.y) &&
        point.x < (b[0] - a[0]) * (point.y - a[1]) / (b[1] - a[1]) + a[0]) inside = !inside;
  }
  return inside;
}
function hitHandle(point, shape) {
  const distance = (x, y) => Math.hypot(point.x - x, point.y - y) * zoom;
  let closest = null, closestDistance = Infinity;
  function consider(mode, index, value, limit) {
    if (value <= limit && value < closestDistance) {
      closest = {mode, index};
      closestDistance = value;
    }
  }
  for (let i = 0; i < 4; i++) {
    const [x, y] = shape.points[i];
    consider("corner", i, distance(x, y), 9);
  }
  for (let i = 0; i < 4; i++) {
    const a = shape.points[i], b = shape.points[(i + 1) % 4];
    consider("edge", i, distance((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), 13);
  }
  if (closest) return closest;
  for (let i = 0; i < 4; i++) {
    const a = shape.points[i], b = shape.points[(i + 1) % 4];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const lengthSquared = dx * dx + dy * dy;
    if (!lengthSquared) continue;
    const t = Math.max(0, Math.min(1, ((point.x - a[0]) * dx + (point.y - a[1]) * dy) / lengthSquared));
    consider("edge", i, distance(a[0] + t * dx, a[1] + t * dy), 6);
  }
  return closest;
}
function newId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
  const text = [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
  return `${text.slice(0, 8)}-${text.slice(8, 12)}-${text.slice(12, 16)}-${text.slice(16, 20)}-${text.slice(20)}`;
}
function startArea(event, point) {
  const before = copyShapes();
  let selected = shapes.find(shape => shape.id === selectedShapeId);
  let target = selected && hitHandle(point, selected);
  if (!target) {
    selected = [...shapes].reverse().find(shape => insideShape(point, shape));
    if (selected) target = hitHandle(point, selected) || {mode: "move"};
  }
  if (!selected || !target) {
    selected = {id: newId(), class_id: selectedClass, points: Array.from({length: 4}, () => [point.x, point.y])};
    shapes.push(selected);
    target = {mode: "create"};
  }
  selectedShapeId = selected.id;
  pointer = {id: event.pointerId, area: true, mode: target.mode, index: target.index,
             shapeId: selected.id, start: point, initial: selected.points.map(p => [...p]), before};
  busy = true; setState(); requestDraw();
}
function updateArea(point) {
  const shape = shapes.find(item => item.id === pointer.shapeId);
  if (!shape) return;
  const x = Math.max(0, Math.min(work.width, point.x));
  const y = Math.max(0, Math.min(work.height, point.y));
  const initial = pointer.initial, proposed = initial.map(p => [...p]);
  if (pointer.mode === "create") {
    const left = Math.min(pointer.start.x, x), right = Math.max(pointer.start.x, x);
    const top = Math.min(pointer.start.y, y), bottom = Math.max(pointer.start.y, y);
    shape.points = [[left, top], [right, top], [right, bottom], [left, bottom]];
    requestDraw(); return;
  }
  if (pointer.mode === "corner") {
    const corner = initial[pointer.index];
    proposed[pointer.index] = [
      Math.max(0, Math.min(work.width, corner[0] + point.x - pointer.start.x)),
      Math.max(0, Math.min(work.height, corner[1] + point.y - pointer.start.y)),
    ];
  } else if (pointer.mode === "edge") {
    const indices = [pointer.index, (pointer.index + 1) % 4];
    const a = initial[indices[0]], b = initial[indices[1]];
    const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (!length) return;
    const nx = -(b[1] - a[1]) / length, ny = (b[0] - a[0]) / length;
    let distance = (point.x - pointer.start.x) * nx + (point.y - pointer.start.y) * ny;
    let min = -Infinity, max = Infinity;
    for (const i of indices) {
      for (const [coordinate, normal, bound] of [[initial[i][0], nx, work.width], [initial[i][1], ny, work.height]]) {
        if (!normal) continue;
        const first = -coordinate / normal, last = (bound - coordinate) / normal;
        min = Math.max(min, Math.min(first, last));
        max = Math.min(max, Math.max(first, last));
      }
    }
    distance = Math.max(min, Math.min(max, distance));
    for (const i of indices) proposed[i] = [initial[i][0] + distance * nx, initial[i][1] + distance * ny];
  } else {
    const indices = [0, 1, 2, 3];
    let dx = point.x - pointer.start.x, dy = point.y - pointer.start.y;
    dx = Math.max(-Math.min(...indices.map(i => initial[i][0])),
                  Math.min(work.width - Math.max(...indices.map(i => initial[i][0])), dx));
    dy = Math.max(-Math.min(...indices.map(i => initial[i][1])),
                  Math.min(work.height - Math.max(...indices.map(i => initial[i][1])), dy));
    for (const i of indices) proposed[i] = [initial[i][0] + dx, initial[i][1] + dy];
  }
  if (validShape(proposed)) shape.points = proposed;
  requestDraw();
}
function finishArea(current) {
  const shape = shapes.find(item => item.id === current.shapeId);
  if (!shape || !validShape(shape.points)) {
    shapes = current.before;
    selectedShapeId = null;
  } else {
    recordShapeChange(current.before);
  }
  busy = false; setState(); requestDraw();
}
function position(event) {
  const rect = canvas.getBoundingClientRect();
  return {x: (event.clientX - rect.left - offsetX) / zoom, y: (event.clientY - rect.top - offsetY) / zoom};
}
function history(from, to, direction) {
  if (busy || !from.length) return;
  const action = from.pop();
  shapes = action[direction].map(shape => ({...shape, points: shape.points.map(point => [...point])}));
  masksCleared = action[`${direction}MasksCleared`];
  if (!shapes.some(shape => shape.id === selectedShapeId)) selectedShapeId = null;
  shapesDirty = true;
  to.push(action); setState(); requestDraw();
}
function deleteArea() {
  if (busy || !selectedShapeId) return;
  const before = copyShapes();
  shapes = shapes.filter(shape => shape.id !== selectedShapeId);
  selectedShapeId = null;
  recordShapeChange(before);
}
function applyClass() {
  if (busy) return;
  const selected = shapes.find(shape => shape.id === selectedShapeId);
  if (!selected || selected.class_id === selectedClass) return;
  const before = copyShapes();
  selected.class_id = selectedClass;
  recordShapeChange(before);
}
function clearPage() {
  if (busy || (!shapes.length && (!savedTiles.size || masksCleared))) return;
  if (!window.confirm("Clear all annotations on this page? Save to make this permanent.")) return;
  const before = copyShapes(), beforeMasksCleared = masksCleared;
  shapes = [];
  selectedShapeId = null;
  if (savedTiles.size) masksCleared = true;
  recordShapeChange(before, beforeMasksCleared);
}
async function save() {
  if (busy || !shapesDirty) return;
  busy = true; setState(); message("");
  try {
    const result = await api(`/api/annotations/${work.id}/shapes`,
                             jsonOptions("PUT", {revision: work.revision, shapes: copyShapes(), clear_masks: masksCleared}));
    work.revision = result.revision;
    if (masksCleared) {
      savedTiles.clear();
      masks.clear();
      predictionImages.clear();
      masksCleared = false;
      undoStack.length = 0;
      redoStack.length = 0;
    }
    shapesDirty = false;
  } catch (error) {message(`Save failed: ${error.message} Unsaved areas remain open in this tab.`);}
  finally {busy = false; setState();}
}
async function resetPage() {
  if (busy || !shapesDirty) return;
  if (!window.confirm("Discard unsaved annotations on this page? Saved annotations and palette colors will be kept.")) return;
  busy = true; setState(); message("");
  try {
    const data = await api(`/api/annotations/${work.id}`);
    work = data.work;
    palette = data.palette;
    shapes = data.shapes;
    savedTiles = new Set(data.tiles.map(([x, y]) => keyOf(x, y)));
    selectedShapeId = null;
    masks.clear();
    predictionImages.clear();
    masksCleared = false;
    shapesDirty = false;
    undoStack.length = 0;
    redoStack.length = 0;
    renderPalette();
    requestDraw();
    message("Restored the last saved annotations.", true);
  } catch (error) {
    message(`Reset failed: ${error.message} Your unsaved annotations are still open in this tab.`);
  } finally {busy = false; setState();}
}
canvas.addEventListener("pointerdown", event => {
  if (busy || !work || pointer) return;
  event.preventDefault();
  canvas.setPointerCapture(event.pointerId);
  if (space || event.button === 1) {
    pointer = {id: event.pointerId, x: event.clientX, y: event.clientY, offsetX, offsetY, pan: true};
    canvas.classList.add("panning"); return;
  }
  if (event.button !== 0) return;
  const point = position(event);
  const selected = shapes.find(shape => shape.id === selectedShapeId);
  if ((point.x < 0 || point.y < 0 || point.x >= work.width || point.y >= work.height) &&
      !(selected && hitHandle(point, selected))) return;
  startArea(event, point);
});
canvas.addEventListener("pointermove", event => {
  if (!work) return;
  const point = position(event);
  $("coordinates").textContent = `X ${Math.floor(point.x).toLocaleString()} · Y ${Math.floor(point.y).toLocaleString()} PX`;
  if (!pointer || pointer.id !== event.pointerId) return;
  if (pointer.area) {
    updateArea(point);
  } else if (pointer.pan) {
    offsetX = pointer.offsetX + event.clientX - pointer.x; offsetY = pointer.offsetY + event.clientY - pointer.y;
    requestDraw();
  }
});
function releasePointer(event) {
  if (!pointer || pointer.id !== event.pointerId) return;
  if (pointer.area) finishArea(pointer);
  pointer = null; canvas.classList.remove("panning");
}
canvas.addEventListener("pointerup", releasePointer);
canvas.addEventListener("pointercancel", releasePointer);
canvas.addEventListener("wheel", event => {
  if (busy) return;
  event.preventDefault();
  const rect = canvas.getBoundingClientRect();
  changeZoom(event.deltaY < 0 ? 1.25 : 0.8, event.clientX - rect.left, event.clientY - rect.top);
}, {passive: false});
$("delete-area").addEventListener("click", deleteArea);
$("apply-class").addEventListener("click", applyClass);
$("prediction-model").addEventListener("change", setState);
$("prediction-select").addEventListener("change", () => {predictionImages.clear(); requestDraw();});
$("predict-page").addEventListener("click", async () => {
  if (busy || !workerOnline || !$("prediction-model").value) return;
  try {
    const result = await api("/api/ml/predict", jsonOptions("POST", {work_id: work.id, model: $("prediction-model").value}));
    requestedPrediction = result.id;
    await refreshPredictions();
  } catch (error) {$("prediction-status").textContent = `Prediction failed: ${error.message}`;}
});
$("opacity").addEventListener("input", event => {opacity = Number(event.target.value) / 100; $("opacity-value").textContent = `${event.target.value}%`; requestDraw();});
$("undo").addEventListener("click", () => history(undoStack, redoStack, "before"));
$("redo").addEventListener("click", () => history(redoStack, undoStack, "after"));
$("save").addEventListener("click", save);
$("clear").addEventListener("click", clearPage);
$("reset").addEventListener("click", resetPage);
$("zoom-in").addEventListener("click", () => {if (!busy) changeZoom(1.25);});
$("zoom-out").addEventListener("click", () => {if (!busy) changeZoom(0.8);});
$("fit").addEventListener("click", () => {if (!busy) fit();});
window.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {event.preventDefault(); save(); return;}
  if (["INPUT", "SELECT", "TEXTAREA"].includes(event.target.tagName)) return;
  if (event.code === "Space") {space = true; event.preventDefault(); requestDraw();}
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
    event.preventDefault();
    if (event.shiftKey) history(redoStack, undoStack, "after"); else history(undoStack, redoStack, "before");
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y") {event.preventDefault(); history(redoStack, undoStack, "after"); return;}
  if (!busy && !event.ctrlKey && !event.metaKey) {
    if (/^[1-5]$/.test(event.key)) $("palette").querySelectorAll(".class-row button")[Number(event.key) - 1].click();
    if ((event.key === "Delete" || event.key === "Backspace") && selectedShapeId) {
      event.preventDefault(); deleteArea();
    }
    if (event.key === "Escape") {selectedShapeId = null; setState(); requestDraw();}
  }
});
window.addEventListener("keyup", event => {if (event.code === "Space") {space = false; requestDraw();}});
window.addEventListener("blur", () => {space = false; requestDraw();});
window.addEventListener("beforeunload", event => {
  if (shapesDirty || pointer?.area) {event.preventDefault(); event.returnValue = "";}
});
window.addEventListener("resize", resize);
async function refreshPredictions() {
  if (!work) return;
  try {
    const data = await api("/api/ml");
    workerOnline = data.worker;
    const models = $("prediction-model"), oldModel = models.value;
    const modelOptions = [new Option(data.models.length ? "Choose a model" : "No background model available", "")];
    for (const model of data.models) modelOptions.push(new Option(`${model.id.slice(0, 12)} · ${model.epochs} epochs`, model.id));
    models.replaceChildren(...modelOptions);
    models.value = data.models.some(model => model.id === oldModel) ? oldModel : "";
    const select = $("prediction-select"), previous = select.value;
    const jobs = data.jobs.filter(job => job.kind === "predict" && job.payload.work_id === work.id);
    const completed = jobs.filter(job => job.status === "succeeded");
    select.replaceChildren(new Option("None", ""), ...completed.map(job => new Option(`${job.created_at} UTC`, job.id)));
    if (requestedPrediction && completed.some(job => job.id === requestedPrediction)) {
      select.value = requestedPrediction;
      requestedPrediction = null;
      predictionImages.clear(); requestDraw();
    } else select.value = completed.some(job => job.id === previous) ? previous : "";
    const running = jobs.find(job => job.status === "queued" || job.status === "running");
    const failed = requestedPrediction && jobs.find(job => job.id === requestedPrediction && job.status === "failed");
    $("prediction-status").textContent = failed ? `Prediction failed: ${failed.error}` :
      running ? `Prediction ${running.status}${running.progress ? ` · ${running.progress}` : ""}` :
      workerOnline ? "Overlay opacity uses model confidence; probabilities are not calibrated." : "Worker unavailable.";
    setState();
  } catch (error) {$("prediction-status").textContent = `Could not load prediction status: ${error.message}`;}
}
async function start() {
  resize();
  try {
    const prepared = await api("/api/annotations/prepare", jsonOptions("POST", {file_id: fileId, page: pageNumber}));
    const data = await api(`/api/annotations/${prepared.id}`);
    work = data.work; tileSize = data.tile_size; palette = data.palette;
    shapes = data.shapes;
    savedTiles = new Set(data.tiles.map(([x, y]) => keyOf(x, y)));
    overview = await loadImage(`/api/annotations/${work.id}/overview`);
    $("source-name").textContent = work.path;
    $("source-details").textContent = `Page ${work.page} · SHA-256 ${work.checksum}${work.dpi ? ` · ${work.dpi} dpi` : ""}`;
    $("canvas-title").textContent = `Page ${work.page}`;
    $("dimensions").textContent = `${work.width.toLocaleString()} × ${work.height.toLocaleString()} SOURCE PIXELS`;
    $("loading").hidden = true; renderPalette(); fit();
    busy = false; setState(); refreshPredictions(); window.setInterval(refreshPredictions, 4000);
  } catch (error) {
    $("loading").replaceChildren();
    const title = document.createElement("strong"), detail = document.createElement("span");
    title.textContent = "Could not prepare this page"; detail.textContent = error.message;
    $("loading").append(title, detail); $("save-state").textContent = "Unavailable";
  }
}
start();
