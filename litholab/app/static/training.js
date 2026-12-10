"use strict";
const $ = id => document.getElementById(id);
const choices = new Map();
let worker = false;
let lastSources = "";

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
function notice(text, error = false) {
  $("ml-notice").textContent = text;
  $("ml-notice").className = text ? `notice${error ? " error" : ""}` : "";
}
function renderSources(sources) {
  const root = $("training-sources");
  root.replaceChildren();
  for (const source of sources) {
    const row = document.createElement("div"), label = document.createElement("span"), select = document.createElement("select");
    row.className = "training-row";
    label.textContent = `${source.path} · page ${source.page} · classes ${source.classes.join(", ")}`;
    select.setAttribute("aria-label", `Split for ${source.path}, page ${source.page}`);
    for (const [value, text] of [["exclude", "Exclude"], ["train", "Training"], ["validation", "Validation"]]) {
      const option = document.createElement("option"); option.value = value; option.textContent = text; select.append(option);
    }
    select.value = choices.get(source.id) || "exclude";
    select.disabled = !!source.masks;
    if (source.masks) label.textContent += " · legacy mask not supported";
    select.addEventListener("change", () => choices.set(source.id, select.value));
    row.append(label, select); root.append(row);
  }
  if (!sources.length) root.textContent = "No saved area annotations yet.";
}
function renderJobs(jobs) {
  const root = $("ml-jobs"); root.replaceChildren();
  if (!jobs.length) {root.textContent = "No jobs yet."; return;}
  for (const job of jobs) {
    const row = document.createElement("div"), heading = document.createElement("strong"), detail = document.createElement("p");
    row.className = "training-job";
    heading.textContent = `${job.kind === "train" ? "Training" : "Prediction"} · ${job.status}`;
    detail.textContent = `${job.created_at} UTC${job.progress ? ` · ${job.progress}` : ""}${job.error ? ` · ${job.error}` : ""}`;
    row.append(heading, detail);
    if (job.metrics_error) {const error = document.createElement("p"); error.textContent = job.metrics_error; row.append(error);}
    if (job.metrics?.length) {
      const last = job.metrics[job.metrics.length - 1], metrics = document.createElement("p");
      metrics.textContent = `Epoch ${last.epoch}: ` + Object.entries(last.validation.classes).map(
        ([name, value]) => `${name} ${value.labeled_pixels ? (value.iou * 100).toFixed(1) + "% IoU" : "not assessed"}`).join(" · ");
      row.append(metrics);
    }
    root.append(row);
  }
}
async function refresh() {
  try {
    const data = await api("/api/ml");
    worker = data.worker;
    $("worker-state").textContent = worker ? "Worker online" : "Worker unavailable";
    $("start-training").disabled = !worker;
    const sources = JSON.stringify(data.sources);
    if (sources !== lastSources) {renderSources(data.sources); lastSources = sources;}
    renderJobs(data.jobs);
  } catch (error) { notice(`Could not load training status: ${error.message}`, true); }
}
$("start-training").addEventListener("click", async () => {
  if (!worker) return;
  const train = [], validation = [];
  for (const [id, choice] of choices) {
    if (choice === "train") train.push(id);
    if (choice === "validation") validation.push(id);
  }
  $("start-training").disabled = true;
  try {
    await api("/api/ml/train", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({train, validation, epochs: Number($("epochs").value)})});
    notice("Training queued. You can continue working while it runs.");
    await refresh();
  } catch (error) {notice(`Could not start training: ${error.message}`, true);}
  finally {$("start-training").disabled = !worker;}
});
refresh();
setInterval(refresh, 3000);
