"use strict";

const FIELD_NAMES = ["brand", "interface", "size"];
const byId = (id) => document.getElementById(id);
const form = byId("draft-form");
const productInput = byId("product");
const reviewButton = byId("review");
const fileButton = byId("file");
const newButton = byId("new-draft");
const fields = Object.fromEntries(FIELD_NAMES.map((name) => [name, byId(name)]));

let products = [];
let guide = {};
let draftId = null;
let revision = 0;
let ready = false;
let reviewing = false;
let filing = false;
let retryingFile = false;
let filingRequest = null;
let filed = null;

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function request(path, data) {
  const options = data === undefined ? { cache: "no-store" } : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  };
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) {
    const message = typeof payload.error === "string" ? payload.error : "The request could not be completed.";
    throw new ApiError(message, response.status);
  }
  return payload;
}

function product() {
  return products.find((entry) => entry.id === productInput.value);
}

function requiredFields() {
  const item = product();
  if (!item) return new Set();
  return new Set([...item.required, ...Object.keys(guide[item.id] || {})]);
}

function draftFields() {
  return Object.fromEntries(FIELD_NAMES.map((name) => [
    name,
    byId(name + "-field").hidden ? "" : fields[name].value.trim(),
  ]));
}

function resetQuestions() {
  for (const input of Object.values(fields)) {
    input.removeAttribute("aria-invalid");
    input.removeAttribute("aria-describedby");
  }
  byId("questions").replaceChildren();
  byId("questions").hidden = true;
}

function showStatus(message, tone = "success") {
  byId("review-summary").hidden = !message;
  byId("review-summary").dataset.tone = tone;
  byId("review-status").textContent = message;
}

function showQuestions(questions) {
  resetQuestions();
  const list = byId("questions");
  for (const question of questions) {
    const li = document.createElement("li");
    li.textContent = question.text;
    list.append(li);
    if (Object.hasOwn(fields, question.field)) {
      fields[question.field].setAttribute("aria-invalid", "true");
      fields[question.field].setAttribute("aria-describedby", "questions");
    }
  }
  list.hidden = questions.length === 0;
}

function renderControls() {
  const loaded = products.length > 0;
  const locked = !loaded || filing || retryingFile || Boolean(filed);
  productInput.disabled = locked;
  for (const input of Object.values(fields)) input.disabled = locked;
  reviewButton.disabled = !loaded || reviewing || filing || retryingFile || Boolean(filed);
  fileButton.disabled = !ready || filing || Boolean(filed);
  newButton.disabled = !loaded || filing || retryingFile;
  reviewButton.textContent = reviewing ? "Reviewing…" : "Review draft";
  fileButton.textContent = filing ? "Filing…" : retryingFile ? "Retry filing" : "File demo request";
  if (ready && !filed) {
    fileButton.classList.add("button-primary");
    fileButton.classList.remove("button-outline");
    reviewButton.classList.add("button-outline");
    reviewButton.classList.remove("button-primary");
  } else {
    reviewButton.classList.add("button-primary");
    reviewButton.classList.remove("button-outline");
    fileButton.classList.add("button-outline");
    fileButton.classList.remove("button-primary");
  }
}

function renderFields() {
  const required = requiredFields();
  for (const name of FIELD_NAMES) {
    byId(name + "-field").hidden = name !== "brand" && !required.has(name);
    const tag = byId(name + "-tag");
    tag.textContent = required.has(name) ? "Required" : "Optional";
    tag.classList.toggle("required", required.has(name));
  }
}

function writeSnapshot(id, guideState) {
  const item = product();
  const record = item && guideState[item.id];
  const el = byId("guide-" + id);
  el.querySelector("code").textContent = JSON.stringify(record ? { [item.id]: record } : null, null, 2);
  byId(id + "-badge").textContent = record ? "Catalogue record" : "No record yet";
}

function renderGuide() {
  const item = product();
  if (!item) return;
  writeSnapshot("before", filed ? filed.before : guide);
  byId("guide-summary").textContent = item.name;
  byId("guide-placeholder").hidden = Boolean(filed);
  byId("guide-after").hidden = !filed;
  byId("after-badge").textContent = "";
  if (filed) writeSnapshot("after", filed.after);
}

function invalidateReview() {
  revision += 1;
  ready = false;
  showStatus("");
  resetQuestions();
  renderControls();
}

function newDraft(restoreFocus = false) {
  draftId = crypto.randomUUID();
  filed = null;
  filingRequest = null;
  retryingFile = false;
  for (const input of Object.values(fields)) input.value = "";
  invalidateReview();
  renderFields();
  renderGuide();
  if (restoreFocus) productInput.focus();
}

async function init() {
  try {
    const data = await request("/api/state");
    products = data.products;
    guide = data.guide;
    productInput.replaceChildren(...products.map((item) => new Option(item.name, item.id)));
    if (products.some((item) => item.id === "adapter")) productInput.value = "adapter";
    newDraft();
  } catch (error) {
    showStatus(error.message || "The local demo could not load.", "error");
    byId("guide-summary").textContent = "The guide could not be loaded.";
  }
}

async function reviewDraft(event) {
  event.preventDefault();
  if (reviewButton.disabled || !product()) return;
  const reviewedRevision = revision;
  reviewing = true;
  ready = false;
  resetQuestions();
  showStatus("Checking the draft…");
  renderControls();
  try {
    const result = await request("/api/review", { product: productInput.value, fields: draftFields() });
    if (reviewedRevision !== revision) return;
    ready = result.ready;
    if (ready) {
      showStatus("Ready to file.");
    } else {
      showStatus("Add the missing specifications and review again.", "caution");
      showQuestions(result.questions);
      if (result.questions[0] && Object.hasOwn(fields, result.questions[0].field)) {
        fields[result.questions[0].field].focus();
      }
    }
  } catch (error) {
    if (reviewedRevision === revision) showStatus(error.message, "error");
  } finally {
    reviewing = false;
    renderControls();
  }
}

function receiptLabel(receipt) {
  if (typeof receipt === "string" || typeof receipt === "number") return String(receipt);
  if (receipt && (receipt.id || receipt.request_id)) return String(receipt.id || receipt.request_id);
  return "";
}

async function fileDraft() {
  if (fileButton.disabled || !product()) return;
  filingRequest ||= { request_id: draftId, product: productInput.value, fields: draftFields() };
  filing = true;
  showStatus("Filing the request…");
  renderControls();
  try {
    filed = await request("/api/file", filingRequest);
    guide = filed.after;
    ready = false;
    retryingFile = false;
    const label = receiptLabel(filed.receipt);
    showStatus(label ? "Filed. Receipt " + label : "Filed. The guide was updated.");
    renderFields();
    renderGuide();
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) {
      filingRequest = null;
      retryingFile = false;
      ready = false;
      showStatus(error.message, "error");
    } else {
      retryingFile = true;
      showStatus("The filing outcome is unknown. Retry to check the same request.", "error");
    }
  } finally {
    filing = false;
    renderControls();
  }
}

productInput.addEventListener("change", () => newDraft());
for (const input of Object.values(fields)) input.addEventListener("input", invalidateReview);
form.addEventListener("submit", reviewDraft);
fileButton.addEventListener("click", fileDraft);
newButton.addEventListener("click", () => newDraft(true));
init();
