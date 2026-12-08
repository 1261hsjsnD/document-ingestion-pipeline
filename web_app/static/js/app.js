"use strict";

const state = {
  file: null, result: null, reviewResult: null, loading: false, documentId: null, searchDocumentId: null,
  supportedExtensions: [], maxUploadBytes: 50 * 1024 * 1024, metadataFields: [],
  structureTables: [], selectedTableIds: new Set(), tablesPage: 1, tablesTotalPages: 1,
  tableRowsPage: 1, tableRowsTotalPages: 1, previewTableId: null,
  structureTemplates: [], templatesPage: 1, templatesTotalPages: 1,
  structureJobId: null, structureJob: null, structureAction: null, structurePageCount: 0,
  tablePublication: null, cloudTableIds: new Set(), textTableIds: new Set(), recordsPage: 1, recordsTotalPages: 1,
  structureConfigured: true,
  activeFilename: null, documentsPage: 1, documentsTotalPages: 1,
};
const $ = (selector) => document.querySelector(selector);
const elements = {
  dropZone: $("#dropZone"), fileInput: $("#fileInput"), fileCard: $("#fileCard"), fileBadge: $("#fileBadge"), fileName: $("#fileName"), fileMeta: $("#fileMeta"), removeFile: $("#removeFile"),
  parseButton: $("#parseButton"), buttonLabel: $("#parseButton .button-label"), errorBox: $("#errorBox"), resultSection: $("#resultSection"), resultContent: $("#resultContent"), resultStats: $("#resultStats"),
  copyButton: $("#copyButton"), downloadButton: $("#downloadButton"), limitText: $("#limitText"), toast: $("#toast"), chunkSection: $("#chunkSection"), chunkMethod: $("#chunkMethod"), chunkSize: $("#chunkSize"), chunkOverlap: $("#chunkOverlap"),
  semanticThreshold: $("#semanticThreshold"), semanticThresholdRow: $("#semanticThresholdRow"), chunkDescription: $("#chunkDescription"), cloudNotice: $("#cloudNotice"), cloudConfirm: $("#cloudConfirm"), previewButton: $("#previewButton"), previewStats: $("#previewStats"), indexButton: $("#indexButton"),
  metadataRows: $("#metadataRows"), showFieldForm: $("#showFieldForm"), newFieldForm: $("#newFieldForm"), newFieldName: $("#newFieldName"), newFieldKey: $("#newFieldKey"), newFieldType: $("#newFieldType"), newFieldDefault: $("#newFieldDefault"), newFieldRequired: $("#newFieldRequired"), cancelField: $("#cancelField"), saveField: $("#saveField"),
  progressPanel: $("#progressPanel"), progressStage: $("#progressStage"), progressValue: $("#progressValue"), progressBar: $("#progressBar"), chunkList: $("#chunkList"), searchSection: $("#searchSection"), searchInput: $("#searchInput"), searchButton: $("#searchButton"), searchResults: $("#searchResults"), systemTime: $("#systemTime"),
  ocrReviewSection: $("#ocrReviewSection"), reviewModel: $("#reviewModel"), reviewCloudConfirm: $("#reviewCloudConfirm"), reviewButton: $("#reviewButton"), reviewStatus: $("#reviewStatus"), reviewSummary: $("#reviewSummary"), reviewActions: $("#reviewActions"), reviewIssues: $("#reviewIssues"), copyReviewButton: $("#copyReviewButton"), downloadReviewButton: $("#downloadReviewButton"),
  structuredSection: $("#structuredSection"), structureTableList: $("#structureTableList"), tableCount: $("#tableCount"), tablesPrev: $("#tablesPrev"), tablesNext: $("#tablesNext"), tablesPageInfo: $("#tablesPageInfo"),
  documentHistoryList: $("#documentHistoryList"), documentHistoryCount: $("#documentHistoryCount"), documentsPrev: $("#documentsPrev"), documentsNext: $("#documentsNext"), documentsPageInfo: $("#documentsPageInfo"),
  tablePreviewPanel: $("#tablePreviewPanel"), tablePreviewTitle: $("#tablePreviewTitle"), tablePreviewCount: $("#tablePreviewCount"), tablePreview: $("#tablePreview"), tableRowsPrev: $("#tableRowsPrev"), tableRowsNext: $("#tableRowsNext"), tableRowsPageInfo: $("#tableRowsPageInfo"),
  structureTemplateSelect: $("#structureTemplateSelect"), templatesPrev: $("#templatesPrev"), templatesNext: $("#templatesNext"), templatesPageInfo: $("#templatesPageInfo"), newStructureTemplate: $("#newStructureTemplate"), structureTemplateForm: $("#structureTemplateForm"), structureTemplateName: $("#structureTemplateName"), structureTemplateDescription: $("#structureTemplateDescription"), structureFieldRows: $("#structureFieldRows"), addStructureField: $("#addStructureField"), suggestStructureFields: $("#suggestStructureFields"), saveStructureTemplate: $("#saveStructureTemplate"),
  structureModel: $("#structureModel"), structureCloudConfirm: $("#structureCloudConfirm"), runStructureButton: $("#runStructureButton"), structureStatus: $("#structureStatus"), structuredResultsPanel: $("#structuredResultsPanel"), structuredResultStats: $("#structuredResultStats"), structuredResultTable: $("#structuredResultTable"), recordsPrev: $("#recordsPrev"), recordsNext: $("#recordsNext"), recordsPageInfo: $("#recordsPageInfo"),
  structurePageControl: $("#structurePageControl"), structurePages: $("#structurePages"), structurePageHint: $("#structurePageHint"),
  structureModelControl: $("#structureModelControl"), structureConsentControl: $("#structureConsentControl"),
  resumeStructureButton: $("#resumeStructureButton"), checkStructureButton: $("#checkStructureButton"), publishStructureButton: $("#publishStructureButton"),
  structureExportButtons: [...document.querySelectorAll(".structure-export")],
};

const chunkDescriptions = {
  smart_structure: "按页、工作表、段落和完整句子递归切分，适合大多数文档。",
  fixed_token: "严格按 Token 窗口切分，适合对比不同块大小的检索效果。",
  document_unit: "优先保持 PDF 页面、PPT 幻灯片和 Excel 工作表边界。",
  semantic: "根据相邻句子的本地向量相似度寻找主题断点。",
  table_aware: "针对 Excel 和文档表格，每块重复表头并尽量不拆散数据行。",
  llm_boundary: "使用阿里云百炼 qwen-flash 选择连续原句边界；表格始终在本地切分。",
};
const stageLabels = { UPLOADED: "文件已上传", PREFLIGHT: "正在进行文件安全预检", RECOVERING: "正在恢复未完成任务", RETRY_WAIT: "处理失败，等待自动重试", RETRYING: "正在重新排队", PARSING: "正在解析和 OCR", PARSED: "解析完成", CHUNKING: "正在切分", EMBEDDING: "正在生成向量", INDEXING: "正在写入向量库", COMPLETED: "向量化完成", FAILED: "处理失败", INTERRUPTED: "任务已中断" };

function extensionOf(filename) { const i = filename.lastIndexOf("."); return i >= 0 ? filename.slice(i).toLowerCase() : ""; }
function formatBytes(bytes) { if (bytes < 1024) return `${bytes} B`; if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`; return `${(bytes / 1024 ** 2).toFixed(1)} MB`; }
function showError(message, retryJobId = null) {
  elements.errorBox.replaceChildren(); const text = document.createElement("span"); text.textContent = message; elements.errorBox.append(text);
  if (retryJobId) { const retry = document.createElement("button"); retry.type = "button"; retry.className = "text-button"; retry.textContent = "重新执行任务"; retry.addEventListener("click", () => retryFailedJob(retryJobId)); elements.errorBox.append(" ", retry); }
  elements.errorBox.hidden = false;
}
function clearError() { elements.errorBox.textContent = ""; elements.errorBox.hidden = true; }
function stat(text, className = "") { const item = document.createElement("span"); item.textContent = text; item.className = className; return item; }
let toastTimer;
function showToast(message) { elements.toast.textContent = message; elements.toast.classList.add("is-visible"); clearTimeout(toastTimer); toastTimer = setTimeout(() => elements.toast.classList.remove("is-visible"), 1800); }
function resetResult() { state.result = null; state.reviewResult = null; state.documentId = null; state.searchDocumentId = null; state.activeFilename = null; resetStructureView(); state.structureTemplates = []; elements.resultContent.textContent = ""; elements.resultStats.replaceChildren(); elements.chunkList.replaceChildren(); elements.previewStats.replaceChildren(); elements.searchResults.replaceChildren(); elements.reviewSummary.replaceChildren(); elements.reviewIssues.replaceChildren(); elements.reviewStatus.hidden = true; elements.reviewStatus.classList.remove("is-error"); elements.reviewActions.hidden = true; elements.ocrReviewSection.hidden = true; elements.resultSection.hidden = true; elements.chunkSection.hidden = true; elements.searchSection.hidden = true; elements.indexButton.hidden = true; elements.cloudConfirm.checked = false; elements.reviewCloudConfirm.checked = false; }
function clearFile() { if (state.loading) return; state.file = null; elements.fileInput.value = ""; elements.fileCard.hidden = true; elements.parseButton.disabled = true; clearError(); resetResult(); }
function selectFile(file) {
  if (state.loading) return; clearError(); resetResult(); const extension = extensionOf(file.name);
  if (!state.supportedExtensions.includes(extension)) return showError(`暂不支持 ${extension || "无后缀"} 格式。`);
  if (file.size === 0) return showError("不能解析空文件。");
  if (file.size > state.maxUploadBytes) return showError(`文件超过 ${formatBytes(state.maxUploadBytes)} 限制。`);
  state.file = file; elements.fileBadge.textContent = extension.slice(1).toUpperCase().slice(0, 5); elements.fileName.textContent = file.name; elements.fileMeta.textContent = `${formatBytes(file.size)} · ${extension.slice(1).toUpperCase()}`; elements.fileCard.hidden = false; elements.parseButton.disabled = false;
}
function setBusy(loading, action = "") { state.loading = loading; elements.removeFile.disabled = loading; elements.dropZone.setAttribute("aria-disabled", String(loading)); elements.parseButton.disabled = loading || !state.file; elements.previewButton.disabled = loading; elements.indexButton.disabled = loading; elements.reviewButton.disabled = loading; updateStructureControls(); elements.saveStructureTemplate.disabled = loading; elements.parseButton.classList.toggle("is-loading", loading && action === "parse"); elements.buttonLabel.textContent = loading && action === "parse" ? "正在解析…" : "解析文档"; elements.progressPanel.hidden = !loading; }
function setProgress(stage, progress) { elements.progressStage.textContent = stageLabels[stage] || stage; elements.progressValue.textContent = `${progress}%`; elements.progressBar.style.width = `${progress}%`; }
function updateChunkControls() { const method = elements.chunkMethod.value; elements.semanticThresholdRow.hidden = method !== "semantic"; elements.cloudNotice.hidden = method !== "llm_boundary"; elements.chunkDescription.textContent = chunkDescriptions[method] || ""; }

function inputForField(field) {
  let input;
  if (field.value_type === "boolean") { input = document.createElement("select"); [["", "未选择"], ["true", "是"], ["false", "否"]].forEach(([value, label]) => { const option = document.createElement("option"); option.value = value; option.textContent = label; input.append(option); }); if (typeof field.default_value === "boolean") input.value = String(field.default_value); }
  else { input = document.createElement("input"); input.type = field.value_type === "number" ? "number" : field.value_type === "date" ? "date" : "text"; if (field.value_type === "tags") input.placeholder = "多个标签用逗号分隔"; if (field.default_value !== null && field.default_value !== undefined) input.value = Array.isArray(field.default_value) ? field.default_value.join(", ") : String(field.default_value); }
  input.dataset.metadataKey = field.field_key; input.dataset.valueType = field.value_type; input.required = Boolean(field.required); return input;
}
function renderMetadataFields() { elements.metadataRows.replaceChildren(); state.metadataFields.forEach((field) => { const row = document.createElement("label"); row.className = "metadata-row"; const name = document.createElement("span"); name.textContent = `${field.display_name}${field.required ? " *" : ""}`; row.append(name, inputForField(field)); elements.metadataRows.append(row); }); if (!state.metadataFields.length) { const empty = document.createElement("p"); empty.className = "empty-hint"; empty.textContent = "暂无自定义字段，添加后会在以后上传时继续显示。"; elements.metadataRows.append(empty); } }
function collectMetadata() { const result = {}; document.querySelectorAll("[data-metadata-key]").forEach((input) => { if (!input.value) return; let value = input.value; if (input.dataset.valueType === "number") value = Number(value); if (input.dataset.valueType === "boolean") value = value === "true"; if (input.dataset.valueType === "tags") value = value.split(",").map((item) => item.trim()).filter(Boolean); result[input.dataset.metadataKey] = value; }); return result; }
async function saveMetadataField() {
  clearError(); if (!elements.newFieldName.value.trim() || !elements.newFieldKey.value.trim()) return showError("请填写显示名称和字段标识。"); let defaultValue = elements.newFieldDefault.value.trim() || null;
  if (defaultValue !== null && elements.newFieldType.value === "number") defaultValue = Number(defaultValue); if (defaultValue !== null && elements.newFieldType.value === "boolean") defaultValue = defaultValue === "true"; if (defaultValue !== null && elements.newFieldType.value === "tags") defaultValue = defaultValue.split(",").map((item) => item.trim()).filter(Boolean);
  const response = await fetch("/api/v1/metadata-fields", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ field_key: elements.newFieldKey.value.trim(), display_name: elements.newFieldName.value.trim(), value_type: elements.newFieldType.value, default_value: defaultValue, required: elements.newFieldRequired.checked }) }); const payload = await response.json().catch(() => null); if (!response.ok) return showError(payload?.error?.message || "字段保存失败。"); state.metadataFields.push(payload); renderMetadataFields(); elements.newFieldForm.hidden = true; elements.newFieldName.value = ""; elements.newFieldKey.value = ""; elements.newFieldDefault.value = ""; showToast("字段模板已保存");
}
async function pollJob(jobId, deadline = Infinity, onProgress = setProgress, shouldContinue = () => true) {
  while (Date.now() < deadline && shouldContinue()) {
    const options = Number.isFinite(deadline) ? { signal: AbortSignal.timeout(8000) } : {};
    const response = await fetch(`/api/v1/jobs/${jobId}`, options);
    const job = await response.json();
    if (!response.ok) throw new Error(job?.error?.message || "无法读取任务状态");
    if (!shouldContinue()) return;
    onProgress(job.stage, job.progress);
    if (job.status === "completed") return job;
    if (job.status === "failed") {
      const error = new Error(job.error_message || "文档处理失败");
      if (job.recoverable) error.retryJobId = jobId;
      throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, 600));
  }
  if (shouldContinue()) throw new Error("索引任务尚未结束，请再次查看发布进度。");
}
async function retryFailedJob(jobId) { clearError(); setBusy(true); try { const response = await fetch(`/api/v1/jobs/${jobId}/retry`, { method: "POST" }); const payload = await response.json().catch(() => null); if (!response.ok) throw new Error(payload?.error?.message || "任务无法重试"); const job = await pollJob(jobId); await showParsedDocument(job.document_id); await loadDocuments(1); showToast("任务重试成功"); } catch (error) { showError(error instanceof Error ? error.message : "任务重试失败", error?.retryJobId); } finally { setBusy(false); } }
function renderChunk(item) {
  const card = document.createElement("article"); card.className = "chunk-card"; const header = document.createElement("div"); header.className = "chunk-header";
  const locator = formatSourceLocator(item.locator || {}) || "正文";
  const metric = item.score === undefined ? `${item.token_count ?? "-"} Token` : `相似度 ${item.score.toFixed(3)}`; header.append(stat(`#${Number(item.chunk_index ?? 0) + 1}`), stat(`${metric} · ${locator}`)); const text = document.createElement("p"); text.textContent = item.text; card.append(header, text); return card;
}
async function showParsedDocument(documentId) {
  const [response, recommendationResponse] = await Promise.all([
    fetch(`/api/v1/documents/${documentId}`),
    fetch(`/api/v1/documents/${documentId}/chunking-recommendation`),
  ]);
  if (!response.ok) throw new Error("解析完成，但读取结果失败。");
  const documentData = await response.json(); resetStructureView(); state.documentId = documentId; state.searchDocumentId = documentId; state.activeFilename = documentData.filename; state.result = { content: documentData.extracted_text || "" };
  const canRenderPages = [".pdf", ".png", ".jpeg", ".jpg", ".bmp", ".tif", ".tiff"].includes(documentData.extension);
  state.structurePageCount = canRenderPages ? (documentData.page_count || (documentData.extension === ".pdf" ? 0 : 1)) : 0;
  elements.structurePageHint.textContent = state.structurePageCount ? `可选第 1 至 ${state.structurePageCount} 页` : "";
  const result = state.result; elements.resultContent.textContent = result.content || "（文档中没有识别到文字）"; elements.systemTime.textContent = new Date(documentData.created_at).toLocaleString();
  const quality = documentData.ocr_quality || []; const lowQuality = quality.filter((item) => Number(item.quality_score) < 0.65);
  elements.resultStats.replaceChildren(
    stat(documentData.ocr_used ? "已使用 OCR" : "文字层直接提取", documentData.ocr_used ? "ocr-tag" : ""),
    stat(`${state.result.content.length} 字符`),
    ...(quality.length ? [stat(`${quality.length} 个 OCR 页面`)] : []),
    ...(lowQuality.length ? [stat(`${lowQuality.length} 页建议复核`, "ocr-tag")] : []),
  );
  if (recommendationResponse.ok) {
    const recommendation = await recommendationResponse.json(); const config = recommendation.recommended;
    elements.chunkMethod.value = config.method; elements.chunkSize.value = config.chunk_size; elements.chunkOverlap.value = config.overlap; elements.semanticThreshold.value = config.semantic_threshold; updateChunkControls();
    elements.chunkDescription.textContent = `系统推荐：${recommendation.reason} 你仍可修改切分方式和参数。`;
  }
  elements.ocrReviewSection.hidden = !documentData.ocr_used; elements.resultSection.hidden = false; elements.chunkSection.hidden = false; elements.searchSection.hidden = documentData.status !== "completed";
  await Promise.all([loadStructureTables(1), loadStructureTemplates(1)]);
  if (!elements.structuredSection.hidden) void restoreStructureJob(documentId);
  elements.resultSection.scrollIntoView({ behavior: "smooth", block: "start" });
}

function setPager(previous, next, label, page, totalPages, total = null) {
  previous.disabled = page <= 1; next.disabled = page >= totalPages;
  label.textContent = `第 ${page} / ${totalPages} 页${total === null ? "" : ` · 共 ${total} 条`}`;
}

async function loadDocuments(page = 1) {
  const response = await fetch(`/api/v1/documents?page=${page}&page_size=6`); const payload = await response.json();
  if (!response.ok) throw new Error(payload?.error?.message || "无法读取历史文档");
  state.documentsPage = payload.page; state.documentsTotalPages = payload.total_pages; elements.documentHistoryCount.textContent = `共 ${payload.total} 份`;
  elements.documentHistoryList.replaceChildren(); payload.items.forEach((documentItem) => {
    const card = document.createElement("div"); card.className = "selectable-item"; const text = document.createElement("span"); text.className = "history-document-text"; const name = document.createElement("strong"); name.textContent = documentItem.filename; const detail = document.createElement("small"); detail.textContent = `${documentItem.status}${documentItem.is_family_active ? " · 当前发布版本" : ""} · ${new Date(documentItem.created_at).toLocaleString()}`; text.append(name, detail);
    const actions = document.createElement("span"); const open = document.createElement("button"); open.type = "button"; open.className = "text-button"; open.textContent = "打开"; open.disabled = !["parsed", "previewed", "completed"].includes(documentItem.status); open.addEventListener("click", () => showParsedDocument(documentItem.id).catch((error) => showError(error.message))); actions.append(open);
    if (documentItem.status === "completed" && !documentItem.is_family_active) { const activate = document.createElement("button"); activate.type = "button"; activate.className = "text-button"; activate.textContent = "设为当前版本"; activate.addEventListener("click", () => activateDocumentVersion(documentItem.id)); actions.append(activate); }
    card.append(text, actions); elements.documentHistoryList.append(card);
  }); if (!payload.items.length) elements.documentHistoryList.textContent = "暂无已处理文档。"; setPager(elements.documentsPrev, elements.documentsNext, elements.documentsPageInfo, payload.page, payload.total_pages, payload.total);
}

async function activateDocumentVersion(documentId) { clearError(); try { const response = await fetch(`/api/v1/documents/${documentId}/activate`, { method: "POST" }); const payload = await response.json().catch(() => null); if (!response.ok) throw new Error(payload?.error?.message || "版本切换失败"); await loadDocuments(state.documentsPage); showToast("已切换当前发布版本"); } catch (error) { showError(error instanceof Error ? error.message : "版本切换失败"); } }

function formatSourceLocator(locator = {}) {
  const parts = [];
  if (locator.sheet) parts.push(`工作表：${locator.sheet}`);
  if (locator.page) parts.push(`第 ${locator.page} 页`);
  if (locator.slide) parts.push(`第 ${locator.slide} 张幻灯片`);
  if (locator.table) parts.push(`表格 ${locator.table}`);
  else if (locator.table_name) parts.push(locator.table_name);
  const firstRow = locator.row || locator.row_start;
  if (firstRow) {
    const lastRow = locator.row_end;
    parts.push(firstRow < lastRow ? `第 ${firstRow}–${lastRow} 行` : `第 ${firstRow} 行`);
  }
  return parts.join(" · ");
}

function structurePagesInput() {
  return state.structurePageCount && !elements.structureTemplateSelect.value ? elements.structurePages.value.trim() : "";
}

function selectedStructurePages() {
  const input = structurePagesInput();
  if (!input) return [];
  const pages = new Set();
  for (const entry of input.replace(/\s*[-–]\s*/g, "-").split(/[,，、\s]+/u)) {
    const range = /^(\d+)(?:-(\d+))?$/.exec(entry);
    if (!range) throw new Error("请输入页码，或用逗号和短横线指定多个页面。");
    const first = Number(range[1]);
    const last = Number(range[2] || range[1]);
    if (first < 1 || first > last || last > state.structurePageCount || last - first >= 100) {
      throw new Error(`请选择 1 至 ${state.structurePageCount} 之间的有效页码，每次最多 100 页。`);
    }
    for (let page = first; page <= last; page += 1) pages.add(page);
    if (pages.size > 100) throw new Error("每次最多处理 100 页。");
  }
  return [...pages].sort((first, second) => first - second);
}

function selectedStructureNeedsCloud() {
  return Boolean(elements.structureTemplateSelect.value || structurePagesInput()
    || [...state.selectedTableIds].some((id) => state.cloudTableIds.has(id)));
}

function updateStructureControls() {
  const busy = state.loading || Boolean(state.structureAction);
  const cloud = selectedStructureNeedsCloud();
  const processing = ["queued", "running"].includes(state.structureJob?.status);
  const showCloud = cloud || (state.structureJob?.resumable && state.structureJob.cloud_required)
    || !elements.structureTemplateForm.hidden;
  elements.structurePageControl.hidden = !state.structurePageCount || Boolean(elements.structureTemplateSelect.value);
  elements.structureModelControl.hidden = !showCloud;
  elements.structureConsentControl.hidden = !showCloud;
  elements.runStructureButton.disabled = busy || processing || (cloud && !state.structureConfigured)
    || (!state.selectedTableIds.size && !structurePagesInput());
  elements.runStructureButton.textContent = cloud && !state.structureConfigured ? "未配置百炼 API Key" : "开始结构化处理";
  elements.suggestStructureFields.disabled = busy || !state.structureConfigured;
  elements.resumeStructureButton.disabled = busy || (state.structureJob?.cloud_required && !state.structureConfigured);
  elements.checkStructureButton.disabled = busy;
  elements.publishStructureButton.disabled = busy;
}

function resetStructureView() {
  state.structureTables = [];
  state.selectedTableIds.clear();
  state.cloudTableIds.clear();
  state.textTableIds.clear();
  state.structureJobId = null;
  state.structureJob = null;
  state.structureAction = null;
  state.tablePublication = null;
  state.structurePageCount = 0;
  state.previewTableId = null;
  elements.structurePages.value = "";
  elements.structureTemplateSelect.value = "";
  elements.structureTemplateForm.hidden = true;
  elements.structureCloudConfirm.checked = false;
  elements.structuredResultTable.replaceChildren();
  elements.structureTableList.replaceChildren();
  elements.structuredSection.hidden = true;
  elements.tablePreviewPanel.hidden = true;
  elements.structuredResultsPanel.hidden = true;
  elements.structureStatus.hidden = true;
  elements.resumeStructureButton.hidden = true;
  elements.checkStructureButton.hidden = true;
  elements.publishStructureButton.hidden = true;
  elements.publishStructureButton.textContent = "按行发布到检索";
  updateStructureControls();
}

async function loadStructureTables(page = 1) {
  if (!state.documentId) return;
  const documentId = state.documentId;
  const response = await fetch(`/api/v1/documents/${documentId}/tables?page=${page}&page_size=8`);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload?.error?.message || "无法读取表格列表");
  if (documentId !== state.documentId) return;
  state.structureTables = payload.items; state.tablesPage = payload.page; state.tablesTotalPages = payload.total_pages;
  elements.tableCount.textContent = `共 ${payload.total} 个表格`;
  elements.structureTableList.replaceChildren();
  payload.items.forEach((table) => {
    const card = document.createElement("div"); card.className = "selectable-item";
    const label = document.createElement("label"); label.className = "table-select-label";
    const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.checked = state.selectedTableIds.has(table.id);
    if (table.requires_visual_model || table.source_kind === "text") state.cloudTableIds.add(table.id);
    if (table.source_kind === "text") state.textTableIds.add(table.id);
    checkbox.addEventListener("change", () => { if (checkbox.checked) state.selectedTableIds.add(table.id); else state.selectedTableIds.delete(table.id); updateStructureControls(); });
    const text = document.createElement("span"); const locator = table.locator?.sheet ? `工作表：${table.locator.sheet}` : table.locator?.slide ? `第 ${table.locator.slide} 张幻灯片` : table.source_kind === "pdf_layout" ? `PDF 第 ${table.locator?.page || "-"} 页 · 本地版面恢复` : table.source_kind === "ocr_text" ? `第 ${table.locator?.page || "-"} 页 · 原图识别` : table.source_kind === "text" ? "普通文本 · 适用字段模板" : "文档原生表格";
    const strong = document.createElement("strong"); strong.textContent = table.name; const small = document.createElement("small"); small.textContent = table.requires_visual_model ? locator : `${locator} · ${table.row_count} 行 × ${table.column_count} 列`; text.append(strong, small); label.append(checkbox, text);
    const preview = document.createElement("button"); preview.type = "button"; preview.className = "text-button"; preview.textContent = "预览"; preview.addEventListener("click", () => loadTableRows(table.id, 1).catch((error) => showError(error.message)));
    card.append(label, preview); elements.structureTableList.append(card);
  });
  if (!payload.items.length) {
    elements.structureTableList.textContent = state.structurePageCount ? "输入页码即可识别原图中的表格。" : "没有检测到可结构化的内容。";
    if (state.structurePageCount === 1 && !elements.structurePages.value) elements.structurePages.value = "1";
  }
  setPager(elements.tablesPrev, elements.tablesNext, elements.tablesPageInfo, payload.page, payload.total_pages, payload.total);
  elements.structuredSection.hidden = payload.total === 0 && !state.structurePageCount;
  updateStructureControls();
}

function renderGrid(container, rows, includeIndex = true) {
  container.replaceChildren();
  if (!rows.length) { container.textContent = "本页没有数据。"; return; }
  const table = document.createElement("table"); table.className = "data-table";
  const width = Math.max(...rows.map((row) => row.values.length), 0); const head = document.createElement("thead"); const headRow = document.createElement("tr");
  if (includeIndex) { const th = document.createElement("th"); th.textContent = "行号"; headRow.append(th); }
  for (let i = 0; i < width; i += 1) { const th = document.createElement("th"); th.textContent = `第 ${i + 1} 列`; headRow.append(th); }
  head.append(headRow); table.append(head); const body = document.createElement("tbody");
  rows.forEach((row) => { const tr = document.createElement("tr"); if (includeIndex) { const index = document.createElement("td"); index.textContent = String(row.row_index + 1); tr.append(index); } for (let i = 0; i < width; i += 1) { const td = document.createElement("td"); td.textContent = row.values[i] ?? ""; tr.append(td); } body.append(tr); });
  table.append(body); container.append(table);
}

async function loadTableRows(tableId, page = 1) {
  const response = await fetch(`/api/v1/tables/${tableId}/rows?page=${page}&page_size=25`); const payload = await response.json();
  if (!response.ok) throw new Error(payload?.error?.message || "无法读取表格内容");
  state.previewTableId = tableId; state.tableRowsPage = payload.page; state.tableRowsTotalPages = payload.total_pages;
  elements.tablePreviewTitle.textContent = payload.table.name; elements.tablePreviewCount.textContent = `${payload.table.row_count} 行 × ${payload.table.column_count} 列`;
  renderGrid(elements.tablePreview, payload.items); setPager(elements.tableRowsPrev, elements.tableRowsNext, elements.tableRowsPageInfo, payload.page, payload.total_pages, payload.total); elements.tablePreviewPanel.hidden = false;
}

async function loadStructureTemplates(page = 1, selectId = null) {
  const response = await fetch(`/api/v1/structure-templates?page=${page}&page_size=8`); const payload = await response.json();
  if (!response.ok) throw new Error(payload?.error?.message || "无法读取字段模板");
  state.structureTemplates = payload.items; state.templatesPage = payload.page; state.templatesTotalPages = payload.total_pages;
  const previous = selectId || elements.structureTemplateSelect.value; elements.structureTemplateSelect.replaceChildren(new Option("自动识别列", ""));
  payload.items.forEach((template) => elements.structureTemplateSelect.append(new Option(`${template.name}（${template.fields.length} 字段）`, template.id)));
  if (previous && payload.items.some((item) => item.id === previous)) elements.structureTemplateSelect.value = previous;
  setPager(elements.templatesPrev, elements.templatesNext, elements.templatesPageInfo, payload.page, payload.total_pages, payload.total);
  updateStructureControls();
}

function addStructureFieldRow(field = {}) {
  const row = document.createElement("div"); row.className = "structure-field-row";
  const key = document.createElement("input"); key.placeholder = "字段标识"; key.value = field.field_key || ""; key.dataset.role = "key";
  const name = document.createElement("input"); name.placeholder = "显示名称"; name.value = field.display_name || ""; name.dataset.role = "name";
  const type = document.createElement("select"); type.dataset.role = "type"; [["text","文本"],["integer","整数"],["number","数字"],["amount","金额"],["date","日期"],["datetime","日期时间"],["boolean","是/否"],["enum","枚举"]].forEach(([value,label]) => type.append(new Option(label,value))); type.value = field.value_type || "text";
  const requiredLabel = document.createElement("label"); requiredLabel.className = "mini-check"; const required = document.createElement("input"); required.type = "checkbox"; required.checked = Boolean(field.required); required.dataset.role = "required"; requiredLabel.append(required, document.createTextNode("必填"));
  const remove = document.createElement("button"); remove.type = "button"; remove.className = "icon-button small"; remove.textContent = "×"; remove.addEventListener("click", () => row.remove());
  row.append(key, name, type, requiredLabel, remove); elements.structureFieldRows.append(row);
}

function collectStructureFields() {
  return [...elements.structureFieldRows.querySelectorAll(".structure-field-row")].map((row) => ({ field_key: row.querySelector('[data-role="key"]').value.trim(), display_name: row.querySelector('[data-role="name"]').value.trim(), value_type: row.querySelector('[data-role="type"]').value, required: row.querySelector('[data-role="required"]').checked, description: "", enum_values: [] })).filter((field) => field.field_key && field.display_name);
}

function openStructureTemplateForm(fields = []) {
  elements.structureTemplateForm.hidden = false; elements.structureFieldRows.replaceChildren(); (fields.length ? fields : [{}, {}]).forEach(addStructureFieldRow);
  updateStructureControls();
}

async function suggestStructureFields() {
  const [tableId] = state.selectedTableIds; if (!tableId) return showError("请先选择一个表格作为字段样例。");
  if (!elements.structureCloudConfirm.checked) return showError("请先确认同意将表格样例发送到百炼。");
  clearError(); setBusy(true); try {
    const response = await fetch(`/api/v1/documents/${state.documentId}/schema-suggestions`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ table_id: tableId, model: elements.structureModel.value, cloud_processing_confirmed: true }) }); const payload = await response.json();
    if (!response.ok) throw new Error(payload?.error?.message || "AI 字段建议失败"); elements.structureTemplateName.value = payload.template_name; openStructureTemplateForm(payload.fields); showToast(`已生成 ${payload.fields.length} 个字段建议`);
  } catch (error) { showError(error.message || "AI 字段建议失败"); } finally { setBusy(false); }
}

async function saveStructureTemplate() {
  const fields = collectStructureFields(); if (!elements.structureTemplateName.value.trim()) return showError("请填写模板名称。"); if (!fields.length) return showError("请至少添加一个完整字段。");
  clearError(); setBusy(true); try {
    const response = await fetch("/api/v1/structure-templates", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: elements.structureTemplateName.value.trim(), description: elements.structureTemplateDescription.value.trim(), fields }) }); const payload = await response.json();
    if (!response.ok) throw new Error(payload?.error?.message || "模板保存失败"); await loadStructureTemplates(1, payload.id); elements.structureTemplateForm.hidden = true; showToast("结构化模板已保存");
  } catch (error) { showError(error.message || "模板保存失败"); } finally { setBusy(false); }
}

function showStructureStatus(message, failed = false) {
  elements.structureStatus.hidden = false;
  elements.structureStatus.textContent = message;
  elements.structureStatus.classList.toggle("is-error", failed);
}

async function structureRequest(url, errorMessage, options = {}) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(12000) });
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw new Error(payload?.error?.message || errorMessage);
  if (!payload) throw new Error(errorMessage);
  return payload;
}

function structurePost(body) {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

async function restoreStructureJob(documentId) {
  try {
    const { job } = await structureRequest(`/api/v1/documents/${documentId}/structure-jobs/latest`, "无法读取最近的结构化任务");
    if (!job || documentId !== state.documentId || state.structureAction || state.structureJobId) return;
    state.structureJobId = job.id;
    state.structureJob = job;
    if (["completed", "failed"].includes(job.status)) {
      await showStructureOutcome(job);
    } else {
      showStructureStatus("已找到进行中的结构化任务。");
      elements.checkStructureButton.hidden = false;
      if (!state.loading) void checkStructureStatus();
    }
    updateStructureControls();
    if (documentId !== state.documentId || !elements.searchSection.hidden) return;
    const lineage = await structureRequest(`/api/v1/documents/${documentId}/lineage`, "无法读取已发布索引");
    const published = lineage.related_documents.find((item) => item.is_family_active && item.current_index_version_id);
    if (published && documentId === state.documentId && elements.searchSection.hidden) {
      state.searchDocumentId = published.id;
      elements.searchSection.hidden = false;
    }
  } catch (error) {
    if (documentId === state.documentId && !state.structureAction) showStructureRequestError(error);
  }
}

function beginStructureAction() {
  if (state.loading || state.structureAction) return null;
  clearError();
  state.structureAction = Symbol();
  updateStructureControls();
  return state.structureAction;
}

function finishStructureAction(action) {
  if (state.structureAction === action) {
    state.structureAction = null;
    updateStructureControls();
  }
}

async function pollStructureJob(jobId, action) {
  const deadline = Date.now() + 6 * 60 * 1000;
  while (Date.now() < deadline && state.structureAction === action) {
    const job = await structureRequest(`/api/v1/structure-jobs/${jobId}`, "无法读取结构化任务");
    if (state.structureAction !== action) return;
    state.structureJob = job;
    if (["completed", "failed"].includes(job.status)) {
      await showStructureOutcome(job);
      return;
    }
    const count = job.total_steps ? ` · 已完成 ${job.completed_steps || 0}/${job.total_steps}` : "";
    const page = job.current_page ? ` · 第 ${job.current_page} 页` : "";
    showStructureStatus(`${job.status === "running" ? "正在处理表格" : "结构化任务已排队"}${count}${page}`);
    await new Promise((resolve) => setTimeout(resolve, 950));
  }
  if (state.structureAction !== action) return;
  elements.checkStructureButton.hidden = false;
  showStructureStatus("任务仍在后台执行，可再次查看进度。");
}

async function showStructureOutcome(job) {
  const failed = job.status === "failed";
  const location = job.failed_page ? `第 ${job.failed_page} 页 · ` : "";
  const completed = job.total_steps ? `（已完成 ${job.completed_steps || 0}/${job.total_steps}）` : "";
  const message = job.record_count ? `结构化完成，共 ${job.record_count} 条记录。` : "处理完成，所选内容没有可发布的数据行。";
  showStructureStatus(failed ? `${location}${job.error_message || "结构化失败"}${completed}` : message, failed);
  elements.resumeStructureButton.hidden = !failed || !job.resumable;
  elements.checkStructureButton.hidden = true;
  elements.publishStructureButton.hidden = failed || !job.record_count;
  elements.structureExportButtons.forEach((button) => { button.hidden = failed; });
  if (failed && !job.record_count) return;
  const usage = job.cloud_required ? [stat(job.model), stat(`${job.total_tokens || 0} Token`), stat(`估算 ¥${job.estimated_cost_cny || 0}`)] : [stat("本地读取")];
  elements.structuredResultStats.replaceChildren(...usage);
  await loadStructuredRecords(1);
}

function recordColumnLabel(record, key) {
  const templateId = state.structureJob?.template_id;
  const template = state.structureTemplates.find((item) => item.id === templateId);
  return record.labels?.[key] || template?.fields.find((item) => item.field_key === key)?.display_name || key;
}

async function saveStructuredRecord(record, data, action) {
  const options = { ...structurePost({ data, review_status: "corrected" }), method: "PATCH" };
  await structureRequest(`/api/v1/structured-records/${record.id}`, "记录保存失败", options);
  if (state.structureAction !== action) return;
  state.tablePublication = null;
  elements.publishStructureButton.textContent = "按行发布到检索";
  await loadStructuredRecords(state.recordsPage);
  showToast("记录修正已保存");
}

function renderStructuredRecords(payload) {
  elements.structuredResultTable.replaceChildren();
  if (!payload.items.length) { elements.structuredResultTable.textContent = "没有生成结构化记录。"; return; }
  const columns = new Map();
  for (const record of payload.items) {
    for (const key of Object.keys(record.data)) {
      const label = recordColumnLabel(record, key);
      columns.set(JSON.stringify([key, label]), { key, label });
    }
  }
  const fields = [...columns.values()];
  const table = document.createElement("table"); table.className = "data-table editable-table";
  const header = table.createTHead().insertRow();
  for (const label of ["来源", ...fields.map((field) => field.label), "置信度", "校验", "操作"]) {
    const heading = document.createElement("th");
    heading.textContent = label;
    header.append(heading);
  }
  const body = table.createTBody();
  for (const record of payload.items) {
    const row = body.insertRow();
    row.insertCell().textContent = formatSourceLocator(record.locator || {}) || (record.source_row ? `第 ${record.source_row} 行` : "—");
    const inputs = new Map();
    for (const { key, label } of fields) {
      const cell = row.insertCell();
      if (!Object.hasOwn(record.data, key) || recordColumnLabel(record, key) !== label) continue;
      const input = document.createElement("input");
      input.value = record.data[key] ?? "";
      input.setAttribute("aria-label", label);
      inputs.set(key, input);
      cell.append(input);
    }
    row.insertCell().textContent = record.confidence;
    const validation = row.insertCell();
    validation.textContent = record.validation.length ? record.validation.join("；") : "通过";
    validation.className = record.validation.length ? "validation-warning" : "validation-ok";
    const save = document.createElement("button");
    save.type = "button";
    save.className = "text-button";
    save.textContent = "保存修正";
    save.addEventListener("click", async () => {
      if (state.structureAction || state.loading) return;
      const action = beginStructureAction();
      save.disabled = true;
      const values = Object.fromEntries([...inputs].map(([key, input]) => [key, input.value || null]));
      try { await saveStructuredRecord(record, values, action); }
      catch (error) { if (state.structureAction === action) showError(error.message); }
      finally { save.disabled = false; finishStructureAction(action); }
    });
    row.insertCell().append(save);
  }
  elements.structuredResultTable.append(table);
}

async function loadStructuredRecords(page = 1) {
  const jobId = state.structureJobId;
  if (!jobId) return;
  const payload = await structureRequest(`/api/v1/structure-jobs/${jobId}/records?page=${page}&page_size=25`, "无法读取结构化结果");
  if (state.structureJobId !== jobId) return;
  state.recordsPage = payload.page;
  state.recordsTotalPages = payload.total_pages;
  renderStructuredRecords(payload);
  setPager(elements.recordsPrev, elements.recordsNext, elements.recordsPageInfo, payload.page, payload.total_pages, payload.total);
  elements.structuredResultsPanel.hidden = false;
}

function showStructureRequestError(error) {
  const timeout = ["TimeoutError", "AbortError"].includes(error.name);
  elements.checkStructureButton.hidden = !state.structureJobId;
  const message = timeout ? "等待任务状态超时，请再次查看进度。" : error.message || "结构化处理失败";
  showStructureStatus(message, true);
}

async function runStructure() {
  const documentId = state.documentId;
  if (!documentId) return;
  let pages;
  try { pages = selectedStructurePages(); } catch (error) { return showError(error.message); }
  const tableIds = [...state.selectedTableIds];
  const templateId = elements.structureTemplateSelect.value || null;
  if (!pages.length && !tableIds.length) return showError("请至少选择一张表格或一页原图。");
  if (!templateId && tableIds.some((id) => state.textTableIds.has(id))) {
    return showError("普通文本需要选择字段模板后再结构化。");
  }
  const confirmed = elements.structureCloudConfirm.checked;
  if (selectedStructureNeedsCloud() && !confirmed) return showError("请先确认同意将选定内容发送到百炼。");
  const action = beginStructureAction();
  if (!action) return;
  showStructureStatus("正在创建结构化任务…");
  try {
    const payload = await structureRequest(
      `/api/v1/documents/${documentId}/structure-jobs`, "结构化任务无法启动",
      structurePost({
        template_id: templateId, table_ids: tableIds, page_numbers: pages,
        model: elements.structureModel.value, cloud_processing_confirmed: confirmed,
      }),
    );
    if (state.structureAction !== action) return;
    state.structureJobId = payload.job_id;
    state.structureJob = null;
    state.tablePublication = null;
    elements.structuredResultsPanel.hidden = true;
    elements.resumeStructureButton.hidden = true;
    elements.checkStructureButton.hidden = true;
    elements.publishStructureButton.textContent = "按行发布到检索";
    elements.structureCloudConfirm.checked = false;
    await pollStructureJob(payload.job_id, action);
  } catch (error) {
    if (state.structureAction === action) showStructureRequestError(error);
  } finally { finishStructureAction(action); }
}

async function checkStructureStatus() {
  const jobId = state.structureJobId;
  const action = jobId && beginStructureAction();
  if (!action) return;
  try { await pollStructureJob(jobId, action); }
  catch (error) { if (state.structureAction === action) showStructureRequestError(error); }
  finally { finishStructureAction(action); }
}

async function resumeStructure() {
  const jobId = state.structureJobId;
  const confirmed = elements.structureCloudConfirm.checked;
  if (!jobId || !state.structureJob?.resumable) return;
  if (state.structureJob.cloud_required && !confirmed) return showError("请重新确认向百炼发送未完成部分。");
  const action = beginStructureAction();
  if (!action) return;
  try {
    await structureRequest(
      `/api/v1/structure-jobs/${jobId}/resume`, "无法续跑任务",
      structurePost({ cloud_processing_confirmed: confirmed }),
    );
    if (state.structureAction !== action) return;
    elements.structureCloudConfirm.checked = false;
    elements.resumeStructureButton.hidden = true;
    await pollStructureJob(jobId, action);
  } catch (error) {
    if (state.structureAction === action) showStructureRequestError(error);
  } finally { finishStructureAction(action); }
}

async function publishStructure() {
  const jobId = state.structureJobId;
  if (!jobId || state.structureJob?.status !== "completed") return;
  const action = beginStructureAction();
  if (!action) return;
  showStructureStatus("正在准备按行发布索引…");
  try {
    let publication = state.tablePublication;
    if (publication?.failed) {
      try {
        await structureRequest(`/api/v1/jobs/${publication.job_id}/retry`, "无法重试索引任务", { method: "POST" });
      } catch (error) {
        if (state.structureAction === action) showStructureStatus(error.message, true);
        return;
      }
      publication.failed = false;
    } else if (!publication) {
      publication = await structureRequest(`/api/v1/structure-jobs/${jobId}/publish`, "索引任务无法启动", { method: "POST" });
    }
    if (state.structureAction !== action) return;
    state.tablePublication = publication;
    elements.publishStructureButton.textContent = "查看发布进度";
    const result = await pollJob(
      publication.job_id, Date.now() + 2 * 60 * 1000,
      (stage, progress) => showStructureStatus(`${stageLabels[stage] || stage} · ${progress}%`),
      () => state.structureAction === action,
    );
    if (!result || state.structureAction !== action) return;
    state.searchDocumentId = publication.document_id;
    elements.searchResults.replaceChildren();
    elements.searchSection.hidden = false;
    elements.publishStructureButton.textContent = "已发布 · 查看状态";
    showStructureStatus("行级索引已发布，可以搜索。");
    elements.searchSection.scrollIntoView({ behavior: "smooth", block: "start" });
    loadDocuments(state.documentsPage).catch(() => {});
  } catch (error) {
    if (state.structureAction !== action) return;
    if (state.tablePublication && error.retryJobId) {
      state.tablePublication.failed = true;
      elements.publishStructureButton.textContent = "重试索引发布";
    }
    const message = ["AbortError", "TimeoutError"].includes(error.name) ? "读取发布进度超时，可再次查看。" : error.message;
    showStructureStatus(message || "索引发布失败", true);
  } finally { finishStructureAction(action); }
}

function renderReviewIssue(issue) {
  const card = document.createElement("article"); card.className = "review-issue";
  const head = document.createElement("div"); head.className = "review-issue-head";
  const labels = [issue.page ? `第 ${issue.page} 页` : "位置未知", issue.issue_type, `置信度：${issue.confidence}`];
  labels.forEach((label, index) => { const badge = document.createElement("span"); badge.className = `review-badge${index === 2 ? ` confidence-${issue.confidence}` : ""}`; badge.textContent = label; head.append(badge); });
  const details = document.createElement("dl");
  [["原文", issue.source_excerpt], ["建议", issue.suggested_text || "请人工核对"], ["原因", issue.reason]].forEach(([name, value]) => { const dt = document.createElement("dt"); dt.textContent = name; const dd = document.createElement("dd"); dd.textContent = value; details.append(dt, dd); });
  card.append(head, details); return card;
}

async function pollOcrReview(reviewId) {
  for (;;) {
    const response = await fetch(`/api/v1/ocr-reviews/${reviewId}`); const review = await response.json();
    if (!response.ok) throw new Error(review?.error?.message || "无法读取 AI 检查状态");
    if (review.status === "completed") return review;
    if (review.status === "failed") throw new Error(review.error_message || `AI 检查失败（${review.error_code || "未知原因"}）`);
    elements.reviewStatus.textContent = review.status === "running" ? "AI 正在按页检查 OCR 文字…" : "AI 检查已排队…";
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
}

async function runOcrReview() {
  if (!state.documentId) return; clearError(); elements.reviewStatus.classList.remove("is-error");
  if (!elements.reviewCloudConfirm.checked) return showError("请先确认同意将 OCR 文字发送到阿里云百炼。");
  setBusy(true); elements.reviewStatus.hidden = false; elements.reviewStatus.textContent = "正在创建 AI 检查任务…"; elements.reviewSummary.replaceChildren(); elements.reviewIssues.replaceChildren(); elements.reviewActions.hidden = true;
  try {
    const response = await fetch(`/api/v1/documents/${state.documentId}/ocr-reviews`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: elements.reviewModel.value, cloud_processing_confirmed: true }) });
    const payload = await response.json().catch(() => null); if (!response.ok) throw new Error(payload?.error?.message || "AI 检查无法启动");
    const review = await pollOcrReview(payload.review_id); state.reviewResult = review;
    elements.reviewStatus.textContent = review.issue_count ? `检查完成，发现 ${review.issue_count} 个疑似问题。` : "检查完成，未发现明显语义问题。";
    elements.reviewSummary.replaceChildren(stat(review.model), stat(`${review.total_tokens} Token`), stat(`估算 ¥${review.estimated_cost_cny}`), ...(review.rejected_count ? [stat(`${review.rejected_count} 条非原文结果已拒绝`)] : []));
    elements.reviewIssues.replaceChildren(...review.issues.map(renderReviewIssue)); elements.reviewActions.hidden = false;
  } catch (error) { elements.reviewStatus.textContent = error instanceof Error ? error.message : "AI 检查失败。"; elements.reviewStatus.classList.add("is-error"); }
  finally { setBusy(false); }
}

function reviewExportPayload() { if (!state.reviewResult) return null; return { document_id: state.documentId, model: state.reviewResult.model, issue_count: state.reviewResult.issue_count, usage: { prompt_tokens: state.reviewResult.prompt_tokens, completion_tokens: state.reviewResult.completion_tokens, total_tokens: state.reviewResult.total_tokens }, estimated_cost_cny: state.reviewResult.estimated_cost_cny, issues: state.reviewResult.issues }; }
async function copyReview() { const payload = reviewExportPayload(); if (!payload) return; await navigator.clipboard.writeText(JSON.stringify(payload, null, 2)); showToast("问题清单已复制"); }
function downloadReview() { const payload = reviewExportPayload(); if (!payload) return; const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" }); const link = document.createElement("a"); link.href = URL.createObjectURL(blob); link.download = `${state.file?.name.replace(/\.[^.]+$/, "") || "document"}-ocr-review.json`; document.body.appendChild(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(link.href), 0); }
async function parseSelectedFile() {
  if (!state.file) return; clearError(); setBusy(true, "parse"); setProgress("UPLOADED", 0); const formData = new FormData(); formData.append("file", state.file, state.file.name); formData.append("metadata", JSON.stringify(collectMetadata()));
  try { const response = await fetch("/api/v1/documents", { method: "POST", body: formData }); const payload = await response.json().catch(() => null); if (!response.ok) throw new Error(payload?.error?.message || `处理失败（HTTP ${response.status}）`); await pollJob(payload.job_id); await showParsedDocument(payload.document_id); await loadDocuments(1); if (payload.deduplicated) showToast("已复用相同文档的解析结果"); } catch (error) { showError(error instanceof Error ? error.message : "解析失败。", error?.retryJobId); } finally { setBusy(false); }
}
async function previewChunks() {
  if (!state.documentId) return; clearError(); if (elements.chunkMethod.value === "llm_boundary" && !elements.cloudConfirm.checked) return showError("请先确认同意将非表格正文发送到阿里云百炼。"); setBusy(true); setProgress("CHUNKING", 45);
  try { const response = await fetch(`/api/v1/documents/${state.documentId}/chunks/preview`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ method: elements.chunkMethod.value, chunk_size: Number(elements.chunkSize.value), overlap: Number(elements.chunkOverlap.value), semantic_threshold: Number(elements.semanticThreshold.value), cloud_processing_confirmed: elements.cloudConfirm.checked }) }); const payload = await response.json().catch(() => null); if (!response.ok) throw new Error(payload?.error?.message || "切片预览失败"); elements.chunkList.replaceChildren(...payload.items.slice(0, 100).map(renderChunk)); const usage = payload.usage || {}; elements.previewStats.replaceChildren(stat(`${payload.items.length} 个切片`), stat(payload.model || "本地切分"), ...(usage.total_tokens ? [stat(`API ${usage.total_tokens} Token`), stat(`估算 ¥${payload.estimated_cost_cny}`)] : [])); if (payload.fallback) { elements.previewStats.append(stat(`百炼切分失败：${payload.fallback}；已改用本地切分`, "ocr-tag")); showToast("已使用本地切分兜底"); } elements.indexButton.hidden = false; setProgress("CHUNKING", 100); } catch (error) { showError(error instanceof Error ? error.message : "切片预览失败。"); } finally { setBusy(false); }
}
async function indexPreview() {
  if (!state.documentId) return; clearError(); setBusy(true); setProgress("EMBEDDING", 5);
  try { const response = await fetch(`/api/v1/documents/${state.documentId}/indexes`, { method: "POST" }); const payload = await response.json().catch(() => null); if (!response.ok) throw new Error(payload?.error?.message || "向量化失败"); await pollJob(payload.job_id); state.searchDocumentId = payload.document_id; elements.searchSection.hidden = false; elements.searchSection.scrollIntoView({ behavior: "smooth", block: "start" }); showToast("向量化完成"); } catch (error) { showError(error instanceof Error ? error.message : "向量化失败。", error?.retryJobId); } finally { setBusy(false); }
}
async function runSearch() { const query = elements.searchInput.value.trim(); if (!query) return; const searchDocumentId = state.searchDocumentId; elements.searchButton.disabled = true; elements.searchResults.textContent = "搜索中…"; try { const response = await fetch("/api/v1/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query, top_k: 10, document_ids: searchDocumentId ? [searchDocumentId] : null }) }); const payload = await response.json(); if (!response.ok) throw new Error(payload?.error?.message || "搜索失败"); if (searchDocumentId !== state.searchDocumentId) return; elements.searchResults.replaceChildren(...payload.hits.map((hit, index) => renderChunk({ ...hit, chunk_index: index }))); if (!payload.hits.length) elements.searchResults.textContent = "没有找到符合条件的内容。"; } catch (error) { if (searchDocumentId === state.searchDocumentId) elements.searchResults.textContent = error instanceof Error ? error.message : "搜索失败"; } finally { elements.searchButton.disabled = false; } }
async function copyResult() { if (!state.result) return; await navigator.clipboard.writeText(state.result.content); showToast("已复制到剪贴板"); }
function downloadResult() { if (!state.result) return; const blob = new Blob([state.result.content], { type: "text/plain;charset=utf-8" }); const link = document.createElement("a"); link.href = URL.createObjectURL(blob); const filename = state.activeFilename || state.file?.name || "result"; link.download = `${filename.replace(/\.[^.]+$/, "") || "result"}.txt`; document.body.appendChild(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(link.href), 0); }
function preventDefaults(event) { event.preventDefault(); event.stopPropagation(); }

["dragenter", "dragover", "dragleave", "drop"].forEach((name) => elements.dropZone.addEventListener(name, preventDefaults)); ["dragenter", "dragover"].forEach((name) => elements.dropZone.addEventListener(name, () => elements.dropZone.classList.add("is-dragging"))); ["dragleave", "drop"].forEach((name) => elements.dropZone.addEventListener(name, () => elements.dropZone.classList.remove("is-dragging")));
elements.dropZone.addEventListener("drop", (event) => { const [file] = event.dataTransfer.files; if (file) selectFile(file); }); elements.dropZone.addEventListener("click", () => { if (!state.loading) elements.fileInput.click(); }); elements.dropZone.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); elements.fileInput.click(); } }); elements.fileInput.addEventListener("change", () => { const [file] = elements.fileInput.files; if (file) selectFile(file); });
elements.removeFile.addEventListener("click", clearFile); elements.parseButton.addEventListener("click", parseSelectedFile); elements.previewButton.addEventListener("click", previewChunks); elements.indexButton.addEventListener("click", indexPreview); elements.reviewButton.addEventListener("click", runOcrReview); elements.copyReviewButton.addEventListener("click", () => copyReview().catch(() => showError("复制失败。"))); elements.downloadReviewButton.addEventListener("click", downloadReview); elements.chunkMethod.addEventListener("change", updateChunkControls); elements.showFieldForm.addEventListener("click", () => { elements.newFieldForm.hidden = false; }); elements.cancelField.addEventListener("click", () => { elements.newFieldForm.hidden = true; }); elements.saveField.addEventListener("click", () => saveMetadataField().catch(() => showError("字段保存失败。"))); elements.copyButton.addEventListener("click", () => copyResult().catch(() => showError("复制失败。"))); elements.downloadButton.addEventListener("click", downloadResult); elements.searchButton.addEventListener("click", runSearch); elements.searchInput.addEventListener("keydown", (event) => { if (event.key === "Enter") runSearch(); });
elements.tablesPrev.addEventListener("click", () => loadStructureTables(state.tablesPage - 1).catch((error) => showError(error.message))); elements.tablesNext.addEventListener("click", () => loadStructureTables(state.tablesPage + 1).catch((error) => showError(error.message)));
elements.tableRowsPrev.addEventListener("click", () => loadTableRows(state.previewTableId, state.tableRowsPage - 1).catch((error) => showError(error.message))); elements.tableRowsNext.addEventListener("click", () => loadTableRows(state.previewTableId, state.tableRowsPage + 1).catch((error) => showError(error.message)));
elements.templatesPrev.addEventListener("click", () => loadStructureTemplates(state.templatesPage - 1).catch((error) => showError(error.message))); elements.templatesNext.addEventListener("click", () => loadStructureTemplates(state.templatesPage + 1).catch((error) => showError(error.message)));
elements.newStructureTemplate.addEventListener("click", () => openStructureTemplateForm()); elements.addStructureField.addEventListener("click", () => addStructureFieldRow()); elements.suggestStructureFields.addEventListener("click", suggestStructureFields); elements.saveStructureTemplate.addEventListener("click", saveStructureTemplate); elements.runStructureButton.addEventListener("click", runStructure);
elements.structureTemplateSelect.addEventListener("change", updateStructureControls);
elements.structurePages.addEventListener("input", updateStructureControls);
elements.resumeStructureButton.addEventListener("click", resumeStructure);
elements.checkStructureButton.addEventListener("click", checkStructureStatus);
elements.publishStructureButton.addEventListener("click", publishStructure);
elements.recordsPrev.addEventListener("click", () => loadStructuredRecords(state.recordsPage - 1).catch((error) => showError(error.message))); elements.recordsNext.addEventListener("click", () => loadStructuredRecords(state.recordsPage + 1).catch((error) => showError(error.message)));
elements.documentsPrev.addEventListener("click", () => loadDocuments(state.documentsPage - 1).catch((error) => showError(error.message))); elements.documentsNext.addEventListener("click", () => loadDocuments(state.documentsPage + 1).catch((error) => showError(error.message)));
elements.structureExportButtons.forEach((button) => button.addEventListener("click", () => { if (state.structureJobId) window.location.href = `/api/v1/structure-jobs/${state.structureJobId}/export?format=${button.dataset.format}`; }));

async function initialize() {
  try {
    const [formatsResponse, chunkResponse, fieldsResponse, llmResponse] = await Promise.all([fetch("/api/v1/formats"), fetch("/api/v1/chunking/options"), fetch("/api/v1/metadata-fields"), fetch("/api/v1/llm/status")]);
    if (!formatsResponse.ok || !chunkResponse.ok || !fieldsResponse.ok || !llmResponse.ok) throw new Error();
    const formats = await formatsResponse.json(), chunks = await chunkResponse.json(), fields = await fieldsResponse.json(), llm = await llmResponse.json();
    state.supportedExtensions = formats.supported_extensions;
    state.maxUploadBytes = formats.max_upload_bytes;
    state.structureConfigured = Boolean(llm.structure_configured);
    if (llm.structure_models?.includes(llm.structure_default_model)) elements.structureModel.value = llm.structure_default_model;
    elements.fileInput.accept = state.supportedExtensions.join(",");
    elements.limitText.textContent = `单文件最大 ${formats.max_upload_mb} MB · OCR 最多 ${formats.max_ocr_pages} 页`;
    chunks.methods.forEach((method) => {
      const option = document.createElement("option");
      option.value = method.value; option.textContent = method.label;
      if (method.value === "llm_boundary" && !llm.configured) { option.disabled = true; option.textContent += "（未配置 Key）"; }
      elements.chunkMethod.append(option);
    });
    elements.chunkMethod.value = chunks.default.method === "llm_boundary" && !llm.configured ? "smart_structure" : chunks.default.method;
    elements.chunkSize.value = chunks.default.chunk_size;
    elements.chunkOverlap.value = chunks.default.overlap;
    elements.semanticThreshold.value = chunks.default.semantic_threshold;
    state.metadataFields = fields.items;
    renderMetadataFields();
    updateChunkControls();
    updateStructureControls();
    await loadDocuments(1);
  } catch { showError("服务初始化失败，请刷新页面重试。"); }
}
initialize();
