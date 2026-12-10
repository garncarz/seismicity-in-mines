"use strict";

const $ = id => document.getElementById(id);
let files = [], pairs = [], byId = new Map(), selected = null, folder = "", page = 1, zoom = 1;
let listLimit = 150, queueLimit = 20;
const imageExtensions = new Set([".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp"]);
const formatOf = file => imageExtensions.has(file.extension) ? "image" : file.extension === ".pdf" ? "pdf" : "other";
const statusNames = {unreviewed: "Unreviewed", in_review: "In review", processed: "Processed"};
const basename = path => path.split("/").pop();
const parent = path => path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
const element = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const button = (text, action, className = "") => {
  const node = element("button", className, text);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
};
function notice(text, error = false) {
  $("notice").textContent = text;
  $("notice").className = text ? (error ? "notice error" : "notice") : "";
}
async function api(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const text = await response.text();
    let message = text;
    try { message = JSON.parse(text).error || text; } catch (_) {
      message = new DOMParser().parseFromString(text, "text/html").querySelector("p")?.textContent || response.statusText;
    }
    throw new Error(message);
  }
  return response.json();
}
function jsonOptions(method, data) {
  return {method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)};
}
async function load() {
  const data = await api("/api/catalog");
  files = data.files;
  pairs = data.relationships;
  byId = new Map(files.map(file => [file.id, file]));
  selected = selected ? byId.get(selected.id) || null : null;
  $("last-import").textContent = data.last_import ? `Last scanned ${data.last_import} UTC` : "No scan yet · scan the archive to begin";
  $("stat-files").textContent = files.length.toLocaleString();
  $("stat-viewable").textContent = files.filter(f => formatOf(f) !== "other" && !f.error).length.toLocaleString();
  $("stat-pairs").textContent = pairs.filter(p => p.decision === "pending").length.toLocaleString();
  $("stat-errors").textContent = files.filter(f => f.error).length.toLocaleString();
  renderTree(); renderList(); renderQueue(); renderDetails();
}
function renderTree() {
  const root = {children: new Map()};
  for (const file of files) {
    let node = root;
    for (const part of parent(file.path).split("/").filter(Boolean)) {
      if (!node.children.has(part)) node.children.set(part, {children: new Map()});
      node = node.children.get(part);
    }
  }
  const tree = $("tree");
  tree.replaceChildren();
  tree.append(button("All folders", () => chooseFolder(""), folder === "" ? "tree-selected" : ""));
  function add(nodes, container, prefix) {
    for (const [name, node] of [...nodes].sort((a, b) => a[0].localeCompare(b[0]))) {
      const path = prefix ? `${prefix}/${name}` : name;
      const row = element("div", "tree-node");
      row.append(button(name, () => chooseFolder(path), folder === path ? "tree-selected" : ""));
      if (node.children.size) {
        const children = element("div", "tree-children");
        add(node.children, children, path);
        row.append(children);
      }
      container.append(row);
    }
  }
  add(root.children, tree, "");
  $("folder-label").textContent = folder || "All folders";
}
function chooseFolder(value) {
  folder = value; listLimit = 150; renderTree(); renderList();
}
function renderList() {
  const query = $("search").value.trim().toLocaleLowerCase();
  const format = $("format").value, status = $("status-filter").value;
  const filtered = files.filter(f =>
    (!folder || parent(f.path) === folder || f.path.startsWith(folder + "/")) &&
    f.path.toLocaleLowerCase().includes(query) && (!format || formatOf(f) === format) &&
    (!status || (status === "error" ? f.error : f.status === status)));
  $("result-count").textContent = filtered.length.toLocaleString();
  const list = $("file-list");
  list.replaceChildren();
  for (const file of filtered.slice(0, listLimit)) {
    const row = button("", () => selectFile(file), `file-row${selected?.id === file.id ? " active" : ""}`);
    const left = element("span", "file-name");
    left.append(element("strong", "", file.name), element("small", "", parent(file.path) || "Archive root"));
    const right = element("span", "file-state");
    right.append(element("b", "type-label", file.extension.slice(1).toUpperCase() || "FILE"),
      element("small", file.error ? "error-text" : "", file.error ? "Read issue" : statusNames[file.status]));
    row.append(left, right); list.append(row);
  }
  if (filtered.length > listLimit) list.append(button(`Show more (${filtered.length - listLimit} remaining)`, () => {listLimit += 150; renderList();}, "show-more"));
  if (!filtered.length) list.append(element("p", "empty", files.length ? "No files match these filters." : "Scan the archive to discover files."));
}
function selectFile(file) {
  selected = file; page = 1; zoom = 1;
  renderList(); renderDetails(); showPreview();
}
function info(dl, label, value) {
  dl.append(element("dt", "", label), element("dd", "", value == null || value === "" ? "Unknown" : String(value)));
}
function renderDetails() {
  const dl = $("metadata"), related = $("relationships");
  dl.replaceChildren(); related.replaceChildren();
  if (!selected) {
    info(dl, "Source", "Not selected");
    related.append(element("p", "empty", "Select a file to see suggestions."));
    $("relationship-count").textContent = "0";
    return;
  }
  $("selected-title").textContent = selected.name;
  $("selected-path").textContent = selected.path;
  $("selected-format").textContent = selected.extension.slice(1).toUpperCase() || "FILE";
  const m = selected.metadata;
  info(dl, "Original path", selected.path);
  info(dl, "Size", selected.size == null ? null : `${(selected.size / 1024 / 1024).toFixed(2)} MB (${selected.size.toLocaleString()} bytes)`);
  info(dl, "Format / mode", [m.format, m.mode].filter(Boolean).join(" / ") || (formatOf(selected) === "other" ? "Unsupported for preview" : null));
  info(dl, "Dimensions", m.width && m.height ? `${m.width.toLocaleString()} × ${m.height.toLocaleString()} px` : null);
  info(dl, "Resolution", m.dpi ? `${m.dpi.join(" × ")} dpi` : null);
  info(dl, "Bits per sample", Array.isArray(m.bits_per_sample) ? m.bits_per_sample.join(", ") : m.bits_per_sample);
  info(dl, "Pages", m.pages);
  info(dl, "SHA-256", selected.checksum);
  info(dl, "Document / borehole", "Unknown");
  info(dl, "Annotation", selected.annotated_pages ? `${selected.annotated_pages} page(s) with saved annotations` : "Not started");
  if (selected.error) info(dl, "Read issue", selected.error);
  const dt = element("dt", "", "Import status"), dd = element("dd");
  const select = element("select", "status-select");
  for (const [value, label] of Object.entries(statusNames)) {
    const option = element("option", "", label); option.value = value; select.append(option);
  }
  select.value = selected.status;
  select.addEventListener("change", async () => {
    try {
      await api(`/api/files/${selected.id}`, jsonOptions("PATCH", {status: select.value}));
      selected.status = select.value; renderList(); notice("Import status saved.");
    } catch (error) { select.value = selected.status; notice(error.message, true); }
  });
  dd.append(select); dl.append(dt, dd);
  const matching = pairs.filter(p => p.a === selected.id || p.b === selected.id);
  $("relationship-count").textContent = matching.length;
  if (!matching.length) related.append(element("p", "empty", "No automatic suggestions for this file."));
  for (const pair of matching) related.append(pairRow(pair, selected.id));
}
function pairRow(pair, currentId = null) {
  const row = element("div", "pair");
  const text = element("div", "pair-info");
  const name = element("div", "pair-names");
  const ids = currentId ? [pair.a === currentId ? pair.b : pair.a] : [pair.a, pair.b];
  ids.forEach((id, index) => {
    if (index) name.append(element("span", "", " ↔ "));
    name.append(button(byId.get(id).path, () => {selectFile(byId.get(id)); window.scrollTo({top: 0, behavior: "smooth"});}, "link-button"));
  });
  text.append(name, element("small", "", `${pair.reasons.join(" · ")} · ${pair.decision}`));
  const actions = element("div", "pair-actions");
  for (const [decision, label] of [["accepted", "Accept"], ["rejected", "Reject"], ["pending", "Reset"]]) {
    if (pair.decision === decision) continue;
    actions.append(button(label, async () => {
      try {
        await api(`/api/relationships/${pair.a}/${pair.b}`, jsonOptions("PUT", {decision}));
        pair.decision = decision; renderDetails(); renderQueue();
        $("stat-pairs").textContent = pairs.filter(p => p.decision === "pending").length.toLocaleString();
        notice("Relationship review saved.");
      } catch (error) { notice(error.message, true); }
    }, "small-button"));
  }
  row.append(text, actions); return row;
}
function renderQueue() {
  const queue = $("queue"), pending = pairs.filter(p => p.decision === "pending");
  queue.replaceChildren();
  $("queue-count").textContent = `${pending.length} pending`;
  for (const pair of pending.slice(0, queueLimit)) queue.append(pairRow(pair));
  if (pending.length > queueLimit) queue.append(button(`Show more (${pending.length - queueLimit} remaining)`, () => {queueLimit += 20; renderQueue();}, "show-more"));
  if (!pending.length) queue.append(element("p", "empty", "No relationships awaiting review."));
}
function showPreview() {
  const image = $("image"), pdf = $("pdf"), placeholder = $("placeholder");
  image.hidden = true; pdf.hidden = true; placeholder.hidden = false;
  image.removeAttribute("src"); pdf.removeAttribute("src");
  $("preview-note").textContent = "Originals are never modified";
  const kind = formatOf(selected), pages = selected.metadata.pages || 1;
  $("page-label").textContent = `Page ${page} / ${pages}`;
  $("prev-page").disabled = page <= 1;
  $("next-page").disabled = page >= pages;
  $("zoom-in").disabled = $("zoom-out").disabled = $("zoom-fit").disabled = kind !== "image" || !!selected.error;
  $("annotate").disabled = kind === "other" || !!selected.error || !selected.checksum;
  if (selected.error || kind === "other") {
    placeholder.replaceChildren(element("strong", "", "Preview unavailable"), element("span", "", selected.error || "This file format is cataloged but cannot be previewed."));
    return;
  }
  placeholder.hidden = true;
  const url = `/api/files/${selected.id}/preview`;
  if (kind === "pdf") {
    pdf.hidden = false; pdf.src = `${url}#page=${page}`;
    $("preview-note").textContent = "Use the PDF viewer controls to zoom";
  } else {
    image.hidden = false;
    image.onerror = () => {image.hidden = true; placeholder.hidden = false; placeholder.replaceChildren(element("strong", "", "Preview could not be rendered"), element("span", "", "The source may have changed or the image format may not be supported. Rescan and try again."));};
    image.onload = () => {zoom = 1; applyZoom();};
    image.src = `${url}?page=${page}`;
    $("preview-note").textContent = "Preview limited to 8,000 px · original unchanged";
  }
  $("zoom-label").textContent = "Fit";
}
function applyZoom() {
  const image = $("image"), viewer = $("viewer");
  const fittedWidth = Math.min(viewer.clientWidth, viewer.clientHeight * image.naturalWidth / image.naturalHeight);
  image.style.width = `${Math.max(1, fittedWidth * zoom)}px`;
  $("zoom-label").textContent = zoom === 1 ? "Fit" : `${Math.round(zoom * 100)}%`;
}
for (const id of ["search", "format", "status-filter"]) $(id).addEventListener("input", () => {listLimit = 150; renderList();});
$("import").addEventListener("click", async () => {
  $("import").disabled = true; $("import").textContent = "Scanning…";
  notice("Scanning and checksumming the archive. This may take a little while.");
  try { const result = await api("/api/import", {method: "POST"}); await load(); notice(`Scan complete: ${result.count.toLocaleString()} files cataloged.`); }
  catch (error) { notice(`Scan failed: ${error.message}`, true); }
  finally { $("import").disabled = false; $("import").textContent = "Rescan archive"; }
});
$("prev-page").addEventListener("click", () => {if (selected && page > 1) {page--; showPreview();}});
$("next-page").addEventListener("click", () => {if (selected && page < (selected.metadata.pages || 1)) {page++; showPreview();}});
$("zoom-in").addEventListener("click", () => {zoom = Math.min(zoom * 1.25, 8); applyZoom();});
$("zoom-out").addEventListener("click", () => {zoom = Math.max(zoom / 1.25, 0.25); applyZoom();});
$("zoom-fit").addEventListener("click", () => {zoom = 1; applyZoom();});
$("annotate").addEventListener("click", () => {
  if (selected) window.location.href = `/${encodeURIComponent(selected.editor_slug)}/${page}`;
});
let drag = null;
$("viewer").addEventListener("pointerdown", event => {
  if (event.target !== $("image")) return;
  drag = {x: event.clientX, y: event.clientY, left: $("viewer").scrollLeft, top: $("viewer").scrollTop};
  $("viewer").setPointerCapture(event.pointerId);
});
$("viewer").addEventListener("pointermove", event => {
  if (drag) { $("viewer").scrollLeft = drag.left - (event.clientX - drag.x); $("viewer").scrollTop = drag.top - (event.clientY - drag.y); }
});
$("viewer").addEventListener("pointerup", () => {drag = null;});
$("viewer").addEventListener("pointercancel", () => {drag = null;});
load().catch(error => notice(`Could not load catalog: ${error.message}`, true));
window.addEventListener("pageshow", event => {
  if (event.persisted) load().catch(error => notice(`Could not reload catalog: ${error.message}`, true));
});
