"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("run-form");
const field = (name) => form.querySelector(`[name="${CSS.escape(name)}"]`);
const start = byId("start-run");
const trial = byId("trial-run");
const cancel = byId("cancel-run");
const runList = byId("run-list");
const logDetails = byId("log-details");
const logs = byId("run-logs");
const replayButtons = [...document.querySelectorAll("[data-replay]")];
const replayLimits = { fx: byId("replay-fx-limit"), mz: byId("replay-mz-limit") };
const compactLayout = matchMedia("(max-width: 1000px)");

const states = {
  queued: "排队中", running: "计算中", complete: "已完成",
  failed: "计算失败", cancelling: "正在取消", cancelled: "已取消",
};
const activeStatuses = ["queued", "running", "cancelling"];
const terminalStatuses = ["complete", "failed", "cancelled"];
const stages = {
  queued: "等待求解", snapshot: "保存模型、运动与网格", solve_coupled: "联合求解各活动段", pairs: "检查结构、夹具与线间净空", summary: "整理结果",
  complete: "计算完成", failed: "计算中断", cancelled: "已停止计算", compare: "比较相邻步长",
};
const timeOptions = { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false };
const timeFormat = new Intl.DateTimeFormat("zh-CN", timeOptions);
const confirmationTimeFormat = new Intl.DateTimeFormat("zh-CN", { ...timeOptions, second: "2-digit" });
const rateFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;

let config;
let runs = [];
let selected = null;
let online = false;
let waiting = false;
let submitting = false;
let invalidInput = null;
let actionRunId = null;
let readingLogRun = null;
let revision = 0;
let historyKey = "";
let queue = {};
let baseline = null;
let undoSettings = null;
let page = "single";
let firstLoad = true;
let modelRevision = 0;
const hasCurrentSettings = () => config?.workbench_version === 4 && Boolean(config.model);
const supportsRunDeletion = () => config?.can_delete_runs === true;
const canDeleteRuns = () => online && supportsRunDeletion() && !actionRunId && !submitting;

async function request(path, body) {
  const response = await fetch(path, body === undefined ? { cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `请求失败（HTTP ${response.status}）。`);
  return data;
}

function text(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function message(id, value, error = false) {
  const element = byId(id);
  text(element, value);
  element.classList.toggle("error", error);
  element.hidden = !value;
}

function activeRun() {
  return runs.find(run => run.status === "running" || run.status === "cancelling")
    || runs.find(run => run.status === "queued" && run.id === queue.active_id)
    || runs.findLast(run => run.status === "queued");
}

function updateStart() {
  const active = activeRun();
  const unavailable = !online || !hasCurrentSettings() || submitting || ChronoModels.busy;
  start.disabled = page !== "single" || unavailable || Boolean(active);
  trial.disabled = start.disabled;
  for (const id of ["edit-run", "refine-run", "retry-run"]) {
    byId(id).disabled = unavailable || Boolean(actionRunId);
  }
  byId("restore-example").disabled = !online || !hasCurrentSettings() || ChronoModels.busy;
  text(byId("queue-summary"), queue.paused ? "已暂停" : queue.pending ? `${queue.pending} 等待` : "");
  byId("update-note").hidden = !online || (hasCurrentSettings() && supportsRunDeletion() && config.can_verify_steps);
  const label = active?.status === "cancelling" ? "正在取消…" : active?.status === "queued" && queue.paused ? "队列已暂停" : "计算进行中";
  text(byId("start-run-label"), submitting ? "正在检查参数…" : active ? label : "运行求解");
  byId("active-run-note").hidden = !online || !active;
  text(byId("active-run-hint"), active?.status === "cancelling" ? "，等待当前过程结束。" : "，可在结果区取消计算。");
}

function connection(isOnline) {
  const changed = online !== isOnline;
  online = isOnline;
  const element = byId("connection");
  element.dataset.state = online ? "online" : "offline";
  text(element, online ? "本机求解器已连接" : "本机求解器未连接");
  updateStart();
  if (changed) {
    renderDetail();
    renderHistory();
    updateBatch();
  }
}

function enableFields(id, enabled) {
  const group = byId(id);
  group.disabled = !enabled;
  group.hidden = !enabled;
}

function updateOutput(toggle, group, interval, sourceRate, description) {
  enableFields(`${group}-fields`, field(toggle).checked);
  const stride = field(interval).valueAsNumber;
  const rate = Number.isInteger(stride) && stride > 0 && sourceRate > 0 ? sourceRate / stride : 0;
  const frequency = rate > 0 ? `约 ${rateFormat.format(rate)} Hz。` : "";
  text(byId(`${group}-hint`), `${description}${frequency}`);
}

function contactSpacingHint(model) {
  const elements = field("elements").valueAsNumber;
  if (!Number.isInteger(elements) || elements < 4 || ChronoModels.mismatch()) return "";
  const { lengths, materials } = ChronoModels.values();
  let widest;
  for (const cable of model.cables) {
    const diameter = materials[cable.id].diameter_mm;
    if (!(diameter > 0)) continue;
    for (const span of cable.spans) {
      if (span.type !== "flexible") continue;
      const spacing = lengths[span.id] / elements;
      const ratio = spacing / diameter;
      if (ratio > (widest?.ratio ?? 1)) widest = { span, diameter, spacing, ratio };
    }
  }
  if (!widest) return "";
  const name = ChronoModels.spanName(model, widest.span.id);
  return `「${name}」平均单元长度约 ${rateFormat.format(widest.spacing)} mm，超过线缆外径 ${rateFormat.format(widest.diameter)} mm。` +
    "节点之间可能漏检接触。建议在「高级参数」增加每段梁单元数，并复核净空。";
}

function updateForm() {
  modelRevision++;
  message("model-note", "");
  const model = ChronoModels.model;
  if (!model) return;
  ChronoModels.sync();
  const sampling = ChronoModels.info;
  const refinements = field("refinements").valueAsNumber;
  const rate = sampling?.fps * sampling?.subframes_per_frame * refinements;
  const label = model.name;
  const end = field("until").valueAsNumber;
  const cycles = field("cycles").valueAsNumber;
  const summary = [label];
  if (Number.isFinite(end) && Number.isFinite(cycles)) {
    summary.push(end >= model.motion.end_frame ? `F${model.motion.start_frame}–F${model.motion.end_frame}，${cycles} 轮` : `截至 F${end}`);
  }
  if (sampling?.fps) summary.push(`${rateFormat.format(sampling.fps)} 帧/秒，每帧 ${sampling.subframes_per_frame} 个子步`);
  if (Number.isFinite(rate) && rate > 0) summary.push(`${rateFormat.format(rate)} Hz 积分`);
  text(byId("sampling-hint"), ChronoModels.mismatch() ? "输入目录已改变，请先检查并载入新模型。" : summary.join(" / "));
  field("contact").disabled = !model.parts?.length;
  if (field("contact").disabled) field("contact").checked = false;
  text(byId("contact-hint"), field("contact").disabled ? "此模型没有结构件。" : "活动段节点可与随动刚体网格接触。");
  const contact = field("contact").checked;
  const fixture = field("fixture_contact");
  fixture.disabled = !model.fixtures?.length;
  if (fixture.disabled) fixture.checked = false;
  text(byId("fixture-hint"), fixture.disabled ? "此模型没有夹具。" :
    fixture.checked ? "跳过本夹具的安装排除区。可在「载荷与接触」单独设置摩擦。" : "开启后，夹具网格可推挤线缆。请先核对安装排除区。");
  const quality = config?.can_verify_steps === true;
  byId("quality-settings").hidden = !quality;
  field("auto_mesh").disabled = !contact && !fixture.checked;
  const automatic = quality && field("auto_mesh").checked && !field("auto_mesh").disabled;
  message("contact-spacing-hint", !automatic && (contact || fixture.checked) ? contactSpacingHint(model) : "");
  const verifying = quality && field("verify_steps").checked;
  enableFields("verify-fields", verifying);
  const doublings = field("max_doublings").valueAsNumber;
  const budget = Number.isInteger(doublings) && doublings >= 1 && doublings <= 4 && Number.isInteger(refinements) && refinements > 0;
  const levels = budget ? Array.from({ length: doublings + 1 }, (_, index) => refinements * 2 ** index) : [];
  text(byId("verify-hint"), !verifying ? "从高级参数指定的细分开始，自动检查缩小步长后结果是否稳定。" :
    budget ? `积分细分 ${levels.join(" → ")}。最多约 ${2 ** levels.length - 1} 倍积分步数，每档保留结果与所选明细。` : "最多加密次数可填 1 至 4 的整数。");
  const coupled = field("mode").value === "coupled";
  const singleCoupled = coupled && ChronoModels.flexible(model).length === 1;
  enableFields("gravity-fields", field("gravity").checked);
  enableFields("contact-fields", contact || coupled);
  enableFields("fixture-fields", fixture.checked);
  byId("fixture-friction-fields").disabled = !fixture.checked || !(field("fixture_mu").valueAsNumber > 0);
  const fields = byId("contact-fields");
  if (singleCoupled) {
    text(fields.querySelector("legend"), contact ? "结构接触参数" : "接触参数");
    text(fields.querySelector(".material-hint"), byId("mode-hint").textContent +
      (contact ? "以下参数用于结构接触。" : "结构接触已关闭，以下参数不影响本次求解。"));
  } else {
    text(fields.querySelector("legend"), coupled ? (contact ? "结构与线间接触参数" : "线间接触参数") : "结构接触参数");
    text(fields.querySelector(".material-hint"), coupled ? "联合求解计算线间接触，结构接触由上方开关控制。" : "梁节点接触球与随动刚体网格计算接触。");
  }
  byId("friction-fields").disabled = !(contact || coupled) || !(field("contact_mu").valueAsNumber > 0);
  const detailRate = Number.isInteger(refinements) && Number.isFinite(rate) ? rate : 0;
  updateOutput("output_nodes", "node-output", "node_output_every", detailRate, "按实际积分步采样，保留初始步和最后一步。");
  updateOutput("output_sections", "section-output", "section_output_every", detailRate, "按实际积分步采样，保留初始步和最后一步。");
  updateOutput("output_mesh", "mesh-output", "mesh_frame_every", sampling?.fps, "按已保存的整数回放帧采样，保留首尾回放帧。");
  const blenderReady = config?.blender_available !== false;
  const pairs = ChronoModels.all(model).length > 1;
  field("clearance").disabled = !blenderReady;
  if (field("clearance").disabled) field("clearance").checked = false;
  text(field("clearance").nextElementSibling, pairs ? "求解后检查净空与线间干涉" : "求解后检查净空与干涉");
  text(byId("clearance-hint"), blenderReady ? "按保存帧检查几何间隙，独立于接触力计算。" : "本机未检测到 Blender，可直接求解并回放。");
  enableFields("safety-fields", field("clearance").checked && (model.parts?.length || model.fixtures?.length));
  renderDraft();
  if (page === "batch") ChronoBatch.preview();
}

function fillForm(params, model = config.model, info) {
  for (const [name, value] of Object.entries({ ...config?.defaults, ...params })) {
    const input = field(name);
    if (!input) continue;
    if (input.type === "checkbox") input.checked = Boolean(value);
    else input.value = value ?? "";
  }
  if (model) ChronoModels.fill(model, params, info);
  byId("model-details").open = Boolean(field("input_dir").value.trim()) && !info;
  updateForm();
}

function formError(input, description) {
  showSettings(true);
  invalidInput = input;
  input.setAttribute("aria-invalid", "true");
  const details = input.closest("details");
  if (details) details.open = true;
  input.focus();
  message("form-error", description, true);
  throw new Error(description);
}

function clearFormError() {
  invalidInput?.removeAttribute("aria-invalid");
  invalidInput = null;
  message("form-error", "");
}

function readNumber(input) {
  if (input.matches(":disabled")) return Number(config.defaults[input.name]);
  const label = input.getAttribute("aria-label") || input.labels[0].firstElementChild.textContent.trim();
  const value = ChronoModels.precise(input);
  if (!Number.isFinite(value)) formError(input, `请为“${label}”输入数值。`);
  if ((input.name === "poisson" || input.hasAttribute("data-poisson")) && (value < 0 || value >= 0.5)) {
    formError(input, "泊松比应大于或等于 0，且小于 0.5。");
  }
  if (input.hasAttribute("data-positive") && value <= 0) formError(input, `请将“${label}”填为大于 0 的数值。`);
  if (input.validity.rangeUnderflow) formError(input, `“${label}”须大于或等于 ${input.min}。`);
  if (input.validity.rangeOverflow) formError(input, `“${label}”须小于或等于 ${input.max}。`);
  if (input.validity.stepMismatch) formError(input, `请将“${label}”填为整数。`);
  return value;
}

function readEta(input) {
  if (input.matches(":disabled")) return config.defaults.section_eta;
  const entries = input.value.split(/[,，]/).map((entry) => entry.trim());
  const stations = entries.map(Number);
  if (entries.some((entry) => !decimal.test(entry)) || stations.some((station) => !Number.isFinite(station) || Math.abs(station) > 1)) {
    formError(input, "截面位置 η 须在 −1 到 +1 之间。请输入用逗号分隔的数值。");
  }
  if (new Set(stations).size !== stations.length) formError(input, "截面位置 η 不能重复。");
  return stations.join(",");
}

function readForm(short = false) {
  if (ChronoModels.busy) throw new Error("请等待待算模型载入。");
  if (ChronoModels.mismatch()) formError(field("input_dir"), "输入目录已改变，请点击检查模型后再求解。");
  const model = ChronoModels.model;
  const params = ChronoModels.values(true);
  for (const input of form.querySelectorAll("input[name], select[name]")) {
    const key = input.name;
    if (input.hasAttribute("data-model-field") || (!config.can_verify_steps && input.closest("#quality-settings"))) continue;
    if (short && key === "cycles") params.cycles = 1;
    else if (short && key === "until") params.until = ChronoModels.trialEnd();
    else if (input.type === "checkbox") params[key] = input.checked && !input.disabled;
    else if (input.type === "number") params[key] = readNumber(input);
    else if (key === "section_eta") params[key] = readEta(input);
    else params[key] = input.value.trim();
  }
  if ((params.contact || params.mode === "coupled") && params.contact_mu > 0 && params.contact_kt === 0 && params.contact_gt === 0) {
    formError(field("contact_kt"), "启用滑动摩擦时，切向刚度和切向阻尼至少有一项须大于 0。");
  }
  if (params.fixture_contact && params.fixture_mu > 0 && params.fixture_kt === 0 && params.fixture_gt === 0) {
    formError(field("fixture_kt"), "启用夹具摩擦时，夹具切向刚度和切向阻尼至少有一项须大于 0。");
  }
  if (params.cycles > 1 && params.until < model.motion.end_frame) {
    formError(field("until"), "多轮计算需要保留第一轮的完整运动。若要提前截止，请将运行循环数设为 1。");
  }
  if (short && !/(^| · )\d+ 帧试算$/.test(params.name)) params.name = [params.name, `${params.until - model.motion.start_frame + 1} 帧试算`].filter(Boolean).join(" · ");
  return params;
}

function dateLabel(value, formatter = timeFormat) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? formatter.format(date) : String(value);
}

function runName(run) {
  if (!run.params?.name && ChronoModels.flexible(run.model).some(span => ChronoModels.spanName(run.model, span.id) !== span.name)) return describe(run);
  return run.name || describe(run);
}

function deletionLabel(run) {
  const date = dateLabel(run.started_at, confirmationTimeFormat);
  return `“${runName(run)}”${date ? `（${date}）` : ""}`;
}

function statusPill(element, status) {
  element.dataset.status = status || "idle";
  text(element, states[status] || "等待计算");
}

function settingsSnapshot() {
  const params = Object.fromEntries([...form.querySelectorAll("[name]:not([data-model-field])")].map(input =>
    [input.name, input.type === "checkbox" ? input.checked : input.value]));
  if (field("auto_mesh").disabled) params.auto_mesh = false;
  return { ...params, ...ChronoModels.values() };
}

function differences(left, right, leftModel, rightModel) {
  const before = { ...config.defaults, ...left };
  const after = { ...config.defaults, ...right };
  const ignored = new Set(["name", ...Object.keys(ChronoModels.materialKeys)]);
  for (const [enabled, options] of [
    ["gravity", ["gravity_x_m_s2", "gravity_y_m_s2", "gravity_z_m_s2"]],
    ["contact", ["contact_kn", "contact_gn", "contact_mu", "contact_kt", "contact_gt"]],
    ["fixture_contact", ["fixture_kn", "fixture_gn", "fixture_mu", "fixture_kt", "fixture_gt"]],
    ["clearance", ["safety_gap_mm"]],
    ["verify_steps", ["max_doublings", "tolerance_pct", "tolerance_mm"]],
    ["output_nodes", ["node_output_every"]], ["output_sections", ["section_eta", "section_output_every"]],
    ["output_mesh", ["mesh_frame_every"]],
  ]) {
    const coupled = enabled === "contact" && (before.mode === "coupled" || after.mode === "coupled");
    if (!coupled && !before[enabled] && !after[enabled]) options.forEach(key => ignored.add(key));
  }
  for (const prefix of ["contact", "fixture"]) {
    if (!Number(before[`${prefix}_mu`]) && !Number(after[`${prefix}_mu`])) {
      ignored.add(`${prefix}_kt`); ignored.add(`${prefix}_gt`);
    }
  }
  const label = value => value === true ? "开" : value === false ? "关" : value === "" ? "未填" : value;
  const common = Object.keys(config.defaults).flatMap(key => {
    const input = field(key);
    if (!input || input.hasAttribute("data-model-field") || ignored.has(key)) return [];
    const format = value => {
      if (input.type === "number" && value !== "") return Number(value);
      if (input.type === "select-one") return [...input.options].find(option => option.value === value)?.text || value;
      if (key === "input_dir") return value.trim() || "未选择";
      if (key === "section_eta") return String(value).split(/[,，]/).map(Number).join(",");
      return label(value);
    };
    const first = format(before[key]), second = format(after[key]);
    if (first === second) return [];
    const name = input.labels[0].querySelector("span").textContent.trim().replace("选填", "");
    const group = key.startsWith("fixture_") && input.type === "number" ? "夹具" : "";
    return [`${group}${name}　${first} → ${second}`];
  });
  return [...ChronoModels.changes(left, right, leftModel, rightModel), ...common];
}

function renderDraft() {
  const block = byId("draft-info");
  const changes = selected && config ? differences({ ...selected.params, ...selected.requested }, settingsSnapshot(), selected.model, ChronoModels.model) : [];
  block.hidden = !changes.length;
  text(byId("draft-label"), `与所选算例有 ${changes.length} 项不同`);
  text(byId("draft-diff"), `所选算例 → 待算参数\n${changes.join("\n")}`);
}

function describe(run) {
  const model = run.model;
  if (!model) return run.name || "未读取模型";
  const lengths = ChronoModels.flexible(model).map(span => `${ChronoModels.spanName(model, span.id)} ${Number(span.length_mm.toFixed(3))}`);
  return `${model.name} · ${lengths.join(" / ")} mm · ${materialDescription(model)}`;
}

function materialDescription(model) {
  return model.cables.map(cable => `${model.cables.length > 1 ? ChronoModels.cableName(model, cable.id) + " " : ""}E ${cable.young_mpa} MPa`).join(" / ");
}

function updateBatch() {
  if (page === "batch") ChronoBatch.update({ runs, queue, online: online && hasCurrentSettings() });
}

function showSettings(show) {
  byId("settings-panel").hidden = !show;
  document.querySelector(".workspace").classList.toggle("wide", !show);
  byId("toggle-settings").setAttribute("aria-expanded", String(show));
  text(byId("toggle-settings"), show ? "收起参数" : "展开参数");
}

function showPage(name) {
  const fromModel = page === "models";
  page = name;
  byId("models-panel").hidden = name !== "models";
  document.querySelector(".workspace").hidden = name === "models";
  byId("single-panel").hidden = name !== "single";
  byId("batch-panel").hidden = name !== "batch";
  byId("single-actions").hidden = name === "batch";
  byId("batch-note").hidden = name !== "batch";
  document.querySelector(".workspace").classList.toggle("batch-view", name === "batch");
  updateStart();
  document.querySelectorAll("nav [data-page]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.page === name)));
  if (name === "models") {
    ChronoReview.pause();
    ChronoModels.preview();
    void ChronoModels.refreshList().catch(error => message("model-status", error.message, true));
  } else if (fromModel) showSettings(true);
  if (name === "batch") {
    ChronoReview.pause();
    showSettings(!compactLayout.matches);
    updateBatch();
  }
}

function inspectRun(run) {
  if (!run) return;
  showPage("single");
  byId("history-dialog").close();
  selectRun(run);
  void refreshSelectedLogs();
  if (compactLayout.matches) showSettings(false);
  if (compactLayout.matches && run.status !== "complete") byId("results-title").scrollIntoView({block: "start"});
  else window.scrollTo(0, 0);
}

function replaceDraft(params, note, model, info, focusField) {
  undoSettings = [settingsSnapshot(), ChronoModels.model, ChronoModels.info];
  byId("undo-preset").hidden = false;
  showSettings(true);
  clearFormError();
  fillForm(params, model, info);
  message("form-note", note);
  if (page === "models") return;
  const target = focusField ? field(focusField) : byId("length-fields").querySelector("input");
  const details = target?.closest("details");
  if (details) details.open = true;
  target?.focus();
}

function renderComparison() {
  const compare = byId("compare-params");
  const reference = selected && baseline?.id !== selected.id && ChronoModels.compatible(selected.model, baseline?.model) ? baseline : null;
  compare.hidden = !reference;
  if (reference) {
    const changes = differences(reference.params, selected.params, reference.model, selected.model);
    text(compare.querySelector("summary"), changes.length ? `与基准有 ${changes.length} 项参数不同` : "与基准的设置一致");
    text(compare.querySelector("div"), `基准 → 当前算例\n${changes.join("\n")}`);
  }
  const report = byId("report-link");
  report.hidden = selected?.status !== "complete" || !online || !hasCurrentSettings();
  if (!report.hidden) report.href = `/api/runs/${selected.id}/report${reference ? `?baseline=${reference.id}` : ""}`;
  byId("swap-runs").hidden = !reference || selected.status !== "complete";
  ChronoReview.select(selected, reference, online && hasCurrentSettings());
}

function renderExports(run) {
  const params = run.params || {};
  byId("exports-section").hidden = run.status !== "complete" || !run.folder
    || !(params.output_nodes || params.output_sections || params.output_mesh);
  byId("export-nodes").hidden = !params.output_nodes;
  byId("export-sections").hidden = !params.output_sections;
  byId("export-mesh").hidden = !params.output_mesh;
  for (const [name, file] of [["nodes", "nodes.csv"], ["sections", "elements.csv"], ["mesh", "mesh.pvd"]]) {
    if (!params[`output_${name}`]) continue;
    text(byId(`export-${name}`).querySelector("span"), ChronoModels.flexible(run.model)
      .map(span => `${name === "mesh" ? "mesh" : "details"}/${span.id}/${file}`).join("、"));
  }
}

function stageName(run) {
  if (run.status === "cancelling") return "正在结束当前过程";
  const match = /^(solve|clearance|mesh)_(.+)$/.exec(run.stage);
  if (match && !(run.stage === "solve_coupled" && run.params.mode === "coupled")) {
    const span = ChronoModels.flexible(run.model).find(item => item.id.toLowerCase() === match[2]);
    if (span) return `${{ solve: "求解", clearance: "检查结构净空", mesh: "导出线梁网格" }[match[1]]} · ${ChronoModels.spanName(run.model, span.id)}`;
  }
  return stages[run.stage] || run.stage || states[run.status] || "";
}

function completedRefinement(run) {
  if (!run.input_digest) return null;
  const settings = ({ name, input_dir, refinements, verify_steps, max_doublings, tolerance_pct, tolerance_mm,
    penetration_limit_mm, auto_mesh, ...other }) => JSON.stringify(other, (key, value) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return value;
    return Object.fromEntries(Object.keys(value).sort().map(name => [name, value[name]]));
  });
  const requested = settings(run.params);
  let best = null;
  for (const item of runs) {
    if (item.status !== "complete" || item.input_digest !== run.input_digest) continue;
    const count = item.params?.refinements;
    if (!Number.isInteger(count) || count <= run.params.refinements || (best && count >= best)) continue;
    if (settings(item.params) === requested) best = count;
  }
  return best;
}

function integrationFailure(run) {
  if (run?.status !== "failed") return;
  const cause = /HHT 未收敛|滑动导向超出可追踪区间|At simulation t=(\d+(?:\.\d+)?) s HHT reached (\d+) iterations\./;
  const saved = cause.test(run.message);
  const prefix = "RuntimeError: ";
  const reason = saved ? run.message : !run.quality && run.logs?.findLast(line => line.startsWith(prefix) && cause.test(line))?.slice(prefix.length);
  if (!reason) return;
  const [, time, iterations] = reason.match(cause);
  const stage = saved ? "" : run.message?.match(/^(正在.+。)退出代码 /)?.[1] || "";
  const detail = time ? `HHT 在 t=${time} s 达到 ${iterations} 次迭代上限。` : reason;
  const current = run.params?.refinements;
  const known = current && completedRefinement(run);
  const refinements = known || (Number.isInteger(current) && current > 0 && current * 2 < 2 ** 31 ? current * 2 : null);
  const hint = known ? `同一工况曾用积分细分 ${known} 算完，仍需核对时间步收敛性。` : "";
  return { message: stage + detail + hint, refinements };
}

function qualityLabel(run) {
  return config?.time_labels?.[run.quality?.time_status] || "未验证";
}

function renderQuality(run) {
  const panel = byId("quality-result");
  const body = byId("quality-body");
  const quality = run.quality;
  panel.hidden = run.status !== "complete" && !quality;
  if (panel.hidden) return;
  const key = [run.id, run.status, run.params.refinements, quality?.levels?.length, quality?.time_status, quality?.warning_count].join("/");
  if (body.dataset.key === key) return;
  body.dataset.key = key;
  const risk = quality?.warning_count > 0 || ["sensitive", "insufficient", "failed"].includes(quality?.time_status);
  panel.classList.toggle("needs-review", risk);
  const count = quality?.warning_count ? ` · ${quality.warning_count} 项提示` : "";
  const penetration = quality?.channels?.some(item => item.exceeded) ? " · 穿透超限" : "";
  const title = quality ? `求解校验 · ${qualityLabel(run)}${penetration}${count}` : "求解校验 · 旧记录未验证";
  text(panel.querySelector("summary"), title);
  body.replaceChildren();
  function add(parent, tag, content, className) {
    const node = document.createElement(tag);
    if (content) node.textContent = content;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }
  if (!quality || !quality.levels) {
    add(body, "p", quality ? "正在载入校验明细…" : "没有逐积分步接触记录和自动步长对比。可载入参数重新计算。", "hint");
    return;
  }
  const number = value => Number.isFinite(value) ? String(Number(value.toPrecision(6))) : "—";
  const pose = item => item.cycle ? `第 ${item.cycle} 轮 F${number(item.frame)}` : "";
  const spanName = item => ChronoModels.spanName(run.model, item.span);
  const { params } = run;
  for (const item of quality.warnings || []) add(body, "p", item, "quality-alert");
  if (quality.time_status === "sensitive") add(body, "p", "相邻步长仍有超差。当前显示最细档，建议继续检查步长、网格与接触参数。", "quality-alert");
  if (quality.time_status === "insufficient") add(body, "p", "相邻成功档或有效数据不足，无法确认时间步稳定性。", "quality-alert");
  if (quality.time_status === "unchecked") add(body, "p", "本次未做步长对比。可在求解校验设置中启用自动复算。", "hint");
  if (quality.clearance_checked === false) add(body, "p", "未检查几何净空。", "hint");
  if (run.requested?.elements !== params.elements && run.requested) add(body, "p", `按线径加密，每段 ${run.requested.elements} → ${params.elements} 个梁单元。`);
  add(body, "h4", "积分步长");
  for (const level of quality.levels) {
    const label = `细分 ${level.refinements} · ${number(level.dt_ms)} ms`;
    const extrema = parent => {
      for (const row of level.extrema || []) {
        const values = Object.entries(row.penetration_mm).map(([kind, peak]) => `${kind}穿透峰值 ${number(peak)}`);
        if (row.structure_mm !== null) values.push(`结构最小净空 ${number(row.structure_mm)}`);
        if (row.fixture_mm !== null) values.push(`夹具最小净空 ${number(row.fixture_mm)}`);
        if (values.length) add(parent, "p", `${spanName(row)} · ${values.join("，")} mm`, "hint");
      }
    };
    if (!level.checks) {
      const state = { complete: "已算完", running: "计算中", failed: "失败", cancelled: "已停止" }[level.status];
      add(body, "p", `${label} · ${state}${level.error ? ` · ${level.error}` : ""}`, level.error ? "quality-alert" : "");
      extrema(body);
      continue;
    }
    const details = add(body, "details", "", "disclosure quality-level");
    const failed = level.checks.filter(item => item.passed === false).length;
    const unknown = level.checks.filter(item => item.passed === null).length;
    add(details, "summary", `${label} · ${failed}/${level.checks.length} 项超差${unknown ? `，${unknown} 项缺数据` : ""}`);
    extrema(details);
    const rank = item => item.passed === false ? 0 : item.passed === null ? 1 : 2;
    for (const item of [...level.checks].sort((first, second) => rank(first) - rank(second))) {
      const entry = add(details, "div", "", "quality-entry");
      const status = item.passed === null ? "缺数据" : item.passed ? "符合" : "超差";
      add(entry, "strong", `${status} · ${spanName(item)} · ${item.label}`, item.passed ? "" : "quality-alert");
      if (item.delta !== null) {
        const pair = item.coarse === null ? "" : `${number(item.coarse)} → ${number(item.fine)}，`;
        add(entry, "p", `${pair}差 ${number(item.delta)}，限 ${number(item.limit)} ${item.unit} ${pose(item)}`);
      }
      if (item.note) add(entry, "p", item.note, "hint");
    }
  }
  if (!quality.channels) return;
  add(body, "h4", `逐步接触 · 穿透阈值 ${params.penetration_limit_mm} mm`);
  if (!quality.channels.length) add(body, "p", "本次未计算接触力。", "hint");
  for (const item of quality.channels) {
    const entry = add(body, "div", "", "quality-entry");
    add(entry, "strong", `${spanName(item)} · ${item.label} · ${item.contact_steps}/${item.steps} 步接触`, item.exceeded ? "quality-alert" : "");
    for (const [label, peak, unit] of [["最大穿透", item.penetration, "mm"], ["单对力峰值", item.force, "N"]]) {
      const button = add(entry, "button", `${label} ${number(peak.value)} ${unit}${peak.value ? ` · ${pose(peak)}` : ""}`, "jump-link");
      button.type = "button";
      button.title = "查看逐步曲线，定位最近回放姿态";
      button.disabled = run.status !== "complete";
      button.onclick = () => ChronoReview.jumpContact(item, unit === "mm" ? "penetration" : "force");
    }
  }
  if (quality.channels.length) add(body, "p", "峰值含初态，检测帧取积分步开始时刻。接触步数仅统计实际积分步。", "hint");
  add(body, "h4", "梁网格与迭代");
  for (const item of quality.mesh) {
    const target = item.target_mm ? `，目标 ≤ ${number(item.target_mm)} mm` : "";
    add(body, "p", `${spanName(item)} · 节点最大间距初始 ${number(item.initial_mm)} mm，源采样 ${number(item.max_mm)} mm${target}。单步最多迭代 ${item.iterations} 次。`);
    for (const guide of item.guides) add(body, "p", `${ChronoModels.anchorName(run.model, guide.id)} · 最大导向偏差 ${number(guide.max_error_mm)} mm。`);
  }
  add(body, "p", "时间步校验只覆盖所列指标。节点接触可能漏检窄障碍，仍需独立复核网格、净空和材料参数。", "hint");
}

function renderDetail() {
  const run = selected;
  byId("empty-result").hidden = Boolean(run);
  byId("run-detail").hidden = !run;
  statusPill(byId("run-status"), run?.status);
  renderComparison();
  if (!run) return;
  text(byId("run-title"), runName(run));
  const params = run.params || {};
  renderQuality(run);
  let contact = "关闭结构接触";
  if (params.contact) contact = params.contact_mu > 0 ? `结构接触 μ=${params.contact_mu}` : "无摩擦结构接触";
  if (params.fixture_contact) contact += ` / 夹具接触 μ=${params.fixture_mu}`;
  if (params.clearance && params.safety_gap_mm > 0) contact += ` / 安全间隙 ${params.safety_gap_mm} mm`;
  const gravity = params.gravity
    ? `重力（${params.gravity_x_m_s2}, ${params.gravity_y_m_s2}, ${params.gravity_z_m_s2}）m/s²`
    : "零重力";
  const refinement = params.refinements && `每子步积分细分 ${params.refinements}`;
  text(byId("run-meta"), [run.model?.name, params.mode === "coupled" ? "联合求解" : "独立求解", run.model && materialDescription(run.model), `${params.elements} 单元`, refinement, `${params.cycles} 轮至 F${params.until}`, contact, gravity, dateLabel(run.started_at)].filter(Boolean).join(" / "));
  byId("progress-section").hidden = run.status === "complete";
  const progress = Math.max(0, Math.min(1, Number(run.progress) || 0));
  byId("run-progress").value = progress;
  text(byId("progress-text"), `${Math.round(100 * progress)}%`);
  text(byId("progress-stage"), stageName(run));
  const failure = integrationFailure(run);
  message("run-message", run.status === "complete" ? "" : failure?.message || run.message || "", run.status === "failed");
  const refine = byId("refine-run");
  refine.hidden = !failure?.refinements;
  if (!refine.hidden) text(refine, `载入并加密至 ${failure.refinements}`);
  renderExports(run);
  const modes = Array.isArray(run.replay_modes) ? run.replay_modes : [];
  byId("replay-section").hidden = !modes.length;
  byId("replay-scale").hidden = !hasCurrentSettings() || !modes.some((mode) => mode in replayLimits);
  const busy = Boolean(actionRunId);
  for (const button of replayButtons) {
    button.hidden = !modes.includes(button.dataset.replay);
    button.disabled = busy || !online;
  }
  byId("point-replay").disabled = busy || !online;
  const folder = byId("open-folder");
  folder.hidden = !run.folder;
  folder.disabled = busy || !online;
  cancel.hidden = !activeStatuses.includes(run.status);
  cancel.disabled = busy || !online || run.status === "cancelling";
  byId("retry-run").hidden = !["failed", "cancelled"].includes(run.status) || runs.some(item => item.retry_of === run.id);
  text(cancel, run.status === "cancelling" ? "正在取消…" : "取消计算");
  const follow = logs.scrollTop + logs.clientHeight >= logs.scrollHeight - 5;
  const logText = run.logs?.length ? run.logs.join("\n") : run.logs ? "本算例暂无日志。" : "正在读取运行日志…";
  text(logs, logText);
  if (follow) logs.scrollTop = logs.scrollHeight;
}

function renderHistory() {
  const deleteDisabled = !canDeleteRuns();
  const filter = byId("history-filter").value.trim().toLowerCase();
  const models = byId("history-model");
  const names = new Map();
  for (const run of runs) {
    if (run.model?.id && !names.has(run.model.id)) names.set(run.model.id, run.model.name);
  }
  const modelId = names.has(models.value) ? models.value : "";
  const key = JSON.stringify([filter, modelId, selected?.id, baseline?.id, deleteDisabled,
    ...runs.map(run => [run.id, run.status, run.model?.id, run.params.elements, run.params.refinements, run.quality?.time_status, run.quality?.warning_count])]);
  if (key === historyKey) return;
  historyKey = key;
  const counts = new Map();
  for (const name of names.values()) counts.set(name, (counts.get(name) || 0) + 1);
  const options = [...names].map(([id, name]) => {
    const label = counts.get(name) === 1 ? name : `${name} · ${id}`;
    const option = new Option(label, id);
    option.title = `${name} · ${id}`;
    return option;
  });
  models.replaceChildren(new Option("全部模型", ""), ...options);
  models.value = modelId;
  models.title = models.selectedOptions[0].title || "全部模型";
  const focused = document.activeElement?.dataset;
  const focusedId = focused?.runId || focused?.deleteRunId || focused?.baseRunId;
  const y = runList.scrollTop;
  const fragment = document.createDocumentFragment();
  const picker = byId("run-picker"), reference = byId("base-picker");
  picker.replaceChildren();
  reference.replaceChildren(new Option("不对比", ""));
  if (!runs.length) picker.add(new Option("暂无算例", ""));
  let nextFocus;
  let selectedButton;
  for (const run of runs) {
    const identity = run.params.name ? `${run.params.name} · ${describe(run)}` : describe(run);
    const details = `${identity} · ${dateLabel(run.started_at)} · ${run.id.slice(0, 5)}`;
    const mode = run.params.mode === "coupled" ? "联合求解" : "独立求解";
    const contact = run.params.contact && run.model?.parts?.length !== 0 ? "启用结构接触" : "关闭结构接触";
    const verification = run.status === "complete" ? ` · ${qualityLabel(run)}${run.quality?.warning_count ? ` · ${run.quality.warning_count} 项提示` : ""}` : "";
    const conditions = `${mode} · ${contact}${run.params.fixture_contact ? " · 启用夹具接触" : ""} · ${run.params.cycles} 轮至 F${run.params.until}` +
      ` · ${run.params.elements} 单元 · 细分 ${run.params.refinements}${verification}`;
    picker.add(new Option(`${run.status === "complete" ? "" : states[run.status] + " · "}${details}`, run.id));
    const comparable = run.id !== selected?.id && run.model?.id && ChronoModels.compatible(run.model, selected?.model);
    if (run.status === "complete" && comparable) reference.add(new Option(details, run.id));
    if (modelId && run.model?.id !== modelId) continue;
    if (!`${details} ${conditions} ${states[run.status]} ${runName(run)}`.toLowerCase().includes(filter)) continue;
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-button";
    button.dataset.runId = run.id;
    if (run.id === selected?.id) {
      button.setAttribute("aria-current", "true");
      selectedButton = button;
    }
    const label = document.createElement("span");
    label.className = "history-name";
    label.textContent = identity;
    const status = document.createElement("span");
    status.className = "status";
    statusPill(status, run.status);
    const time = document.createElement("span");
    time.className = "history-time";
    time.textContent = `${dateLabel(run.started_at, confirmationTimeFormat)} · ${conditions} · ${run.id.slice(0, 5)}`;
    button.append(label, status, time);
    item.append(button);
    if (run.id === focusedId) nextFocus = button;
    if (run.status === "complete") {
      const pin = document.createElement("button");
      pin.type = "button";
      pin.className = "button compact secondary";
      pin.dataset.baseRunId = run.id;
      pin.textContent = run.id === baseline?.id ? "取消基准" : "设为基准";
      pin.disabled = !comparable;
      if (!comparable) pin.title = "请选择同一模型和分段的另一条算例。";
      if (run.id === focused?.baseRunId && comparable) nextFocus = pin;
      item.append(pin);
    }
    if (terminalStatuses.includes(run.status)) {
      const deleteButton = document.createElement("button");
      deleteButton.type = "button";
      deleteButton.className = "button danger compact history-delete";
      deleteButton.dataset.deleteRunId = run.id;
      deleteButton.setAttribute("aria-label", `删除算例${deletionLabel(run)}`);
      deleteButton.textContent = "删除";
      deleteButton.disabled = deleteDisabled;
      item.append(deleteButton);
      if (run.id === focused?.deleteRunId && !deleteDisabled) nextFocus = deleteButton;
    }
    fragment.append(item);
  }
  runList.replaceChildren(fragment);
  picker.value = selected?.id || "";
  reference.value = baseline?.id || "";
  for (const menu of [picker, reference]) menu.title = menu.selectedOptions[0]?.text || "";
  runList.scrollTop = y;
  if (focusedId) (nextFocus || selectedButton || byId("history-title")).focus({ preventScroll: true });
  byId("empty-history").hidden = Boolean(runList.children.length);
  text(byId("empty-history"), runs.length ? "找不到符合条件的算例。" : "提交算例后会在这里保留记录。");
  text(byId("run-count"), runs.length ? String(runs.length) : "");
}

function selectRun(run) {
  if (selected?.id !== run?.id) {
    message("action-message", "");
    byId("quality-result").open = false;
    logDetails.open = run?.status === "failed";
    byId("replay-scale").open = false;
    for (const input of Object.values(replayLimits)) {
      if (!byId("lock-scale").checked) input.value = "";
      input.removeAttribute("aria-invalid");
    }
  } else if (selected?.status !== "failed" && run?.status === "failed") {
    logDetails.open = true;
  }
  if (run && !run.logs && selected?.id === run.id && selected.status === run.status && selected.logs) {
    const sameLevel = selected.params.refinements === run.params.refinements && selected.quality?.time_status === run.quality?.time_status;
    if (sameLevel) run = { ...run, logs: selected.logs, quality: selected.quality };
  }
  const changed = selected?.id !== run?.id;
  selected = run;
  baseline = runs.find(item => item.id === baseline?.id && item.status === "complete" && item.id !== run?.id && ChronoModels.compatible(item.model, run?.model)) || null;
  if (changed) renderDraft();
  updateStart();
  renderDetail();
  renderHistory();
  updateBatch();
}

function storeRun(run) {
  revision++;
  const index = runs.findIndex((item) => item.id === run.id);
  if (index < 0) runs.unshift(run);
  else runs[index] = run;
}

async function refreshSelectedLogs() {
  const run = selected;
  if (!online || !run || readingLogRun?.id === run.id) return;
  if (run.logs && !(activeStatuses.includes(run.status) && (logDetails.open || byId("quality-result").open))) return;
  const version = revision;
  readingLogRun = run;
  const isCurrent = () => readingLogRun === run && revision === version && selected?.id === run.id && selected.status === run.status;
  try {
    const detail = await request(`/api/runs/${encodeURIComponent(run.id)}`);
    if (isCurrent() && detail.status === selected.status) selectRun({ ...selected, logs: detail.logs, quality: detail.quality });
  } catch (error) {
    if (isCurrent() && !selected.logs) text(logs, `无法读取运行日志。${error.message}`);
  } finally {
    if (readingLogRun === run) readingLogRun = null;
  }
}

async function refresh() {
  if (waiting) return;
  waiting = true;
  const version = revision;
  try {
    if (!config || !hasCurrentSettings()) {
      config = await request("/api/config");
      if (!hasCurrentSettings()) {
        connection(true);
        return;
      }
      try {
        const info = await request("/api/model/check", { input_dir: config.defaults.input_dir });
        fillForm(config.defaults, info.model, info);
      } catch (error) {
        config = null;
        message("form-error", error.message, true);
        throw error;
      }
      clearFormError();
    }
    const data = await request("/api/runs");
    connection(true);
    if (version === revision) {
      runs = data.runs;
      queue = data.queue || {};
      if (firstLoad) {
        if (!runs.length && page === "single") showPage("models");
        else {
          void ChronoModels.refreshList().catch(error => message("model-status", error.message, true));
          if (compactLayout.matches && runs.length) showSettings(false);
        }
      }
      firstLoad = false;
      selectRun(runs.find((run) => run.id === selected?.id) || activeRun() || runs[0] || null);
      await refreshSelectedLogs();
    }
  } catch (error) {
    console.error("工作台刷新失败", error);
    connection(false);
  } finally {
    waiting = false;
  }
}

form.addEventListener("input", () => {
  clearFormError();
  message("form-note", "");
  updateForm();
});
byId("restore-example").addEventListener("click", () => {
  if (hasCurrentSettings()) void ChronoModels.switchTo(config.defaults.input_dir);
});
byId("undo-preset").addEventListener("click", () => {
  if (!undoSettings) return;
  clearFormError();
  fillForm(...undoSettings);
  undoSettings = null;
  byId("undo-preset").hidden = true;
  message("form-note", "已恢复载入前的参数。");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (page !== "single" || !online || !hasCurrentSettings() || submitting || activeRun()) return;
  clearFormError();
  message("form-note", "");
  submitting = true;
  updateStart();
  renderHistory();
  try {
    const short = event.submitter === trial;
    const run = await request("/api/runs", readForm(short));
    storeRun(run);
    inspectRun(run);
    if (short) message("form-note", `本次试算仅取首轮 F${run.model.motion.start_frame}–F${run.params.until}。完整工况设置已保留。`);
  } catch (error) {
    message("form-error", error.message, true);
  } finally {
    submitting = false;
    updateStart();
    renderHistory();
  }
});

runList.addEventListener("click", (event) => {
  const control = event.target.closest("button")?.dataset;
  const id = control?.deleteRunId || control?.runId || control?.baseRunId;
  const run = runs.find((item) => item.id === id);
  if (!run) return;
  if (control.deleteRunId) {
    void deleteRun(run);
    return;
  }
  if (control.baseRunId) {
    baseline = baseline?.id === id ? null : run;
    selectRun(selected);
    return;
  }
  inspectRun(run);
});

byId("show-active-run").addEventListener("click", (event) => {
  event.preventDefault();
  const active = activeRun();
  if (!active) return;
  inspectRun(active);
  (cancel.disabled ? byId("results-title") : cancel).focus();
});

logDetails.addEventListener("toggle", () => {
  if (logDetails.open) void refreshSelectedLogs();
});

byId("edit-run").addEventListener("click", () => ChronoModels.loadRun(selected));
byId("refine-run").addEventListener("click", () => {
  const refinements = integrationFailure(selected)?.refinements;
  if (refinements) void ChronoModels.loadRun(selected, refinements);
});

function setActionRun(id) {
  actionRunId = id;
  updateStart();
  renderDetail();
  renderHistory();
}

async function deleteRun(run) {
  if (!canDeleteRuns() || !terminalStatuses.includes(run.status)) return;
  const label = deletionLabel(run);
  if (!window.confirm(`删除算例${label}？\n\n此算例的结果文件将被永久删除。`)) return;
  setActionRun(run.id);
  message("history-message", `正在删除算例${label}…`);
  try {
    const result = await request(`/api/runs/${encodeURIComponent(run.id)}/delete`, {});
    if (result.id !== run.id) throw new Error("无法确认算例是否已删除。");
    const index = runs.findIndex((item) => item.id === run.id);
    revision++;
    runs = runs.filter((item) => item.id !== run.id);
    if (readingLogRun?.id === run.id) readingLogRun = null;
    selectRun(selected?.id === run.id ? runs[index] || runs[index - 1] || null : selected);
    void refreshSelectedLogs();
    message("history-message", result.warning || `已删除算例${label}。`, Boolean(result.warning));
  } catch (error) {
    message("history-message", error.message, true);
  } finally {
    setActionRun(null);
  }
}

async function action(endpoint, payload, success) {
  const id = selected?.id;
  if (!id || actionRunId || !online) return;
  message("action-message", "");
  setActionRun(id);
  try {
    const result = await request(`/api/runs/${encodeURIComponent(id)}/${endpoint}`, payload);
    if (endpoint === "retry") {
      storeRun(result);
      if (selected?.id === id) inspectRun(result);
    } else if (result.id === id && result.status) {
      storeRun(result);
      if (selected?.id === id) selectRun(result);
    }
    if (selected?.id === id) message("action-message", success);
  } catch (error) {
    if (selected?.id === id) message("action-message", error.message, true);
  } finally {
    setActionRun(null);
  }
}

for (const input of Object.values(replayLimits)) {
  input.addEventListener("input", () => {
    ChronoReview.refreshScale();
    if (input.hasAttribute("aria-invalid")) {
      input.removeAttribute("aria-invalid");
      message("action-message", "");
    }
  });
}
for (const button of [...replayButtons, byId("point-replay")]) {
  button.addEventListener("click", () => {
    const color = button.dataset.replay || button.dataset.color;
    const input = replayLimits[color];
    const here = button.id === "point-replay" || byId("replay-here").checked;
    const payload = { color, ...(here ? ChronoReview.pose() : {}) };
    if (input && (input.value || input.validity.badInput)) {
      const limit = input.valueAsNumber;
      if (!Number.isFinite(limit) || limit <= 0) {
        input.setAttribute("aria-invalid", "true");
        byId("replay-scale").open = true;
        message("action-message", "色标上限应为大于 0 的数值。留空使用自动色标。", true);
        input.focus();
        return;
      }
      payload.limit = limit;
    }
    for (const limitInput of Object.values(replayLimits)) limitInput.removeAttribute("aria-invalid");
    void action("replay", payload, "已请求打开 Chrono 回放窗口。");
  });
}
byId("open-folder").addEventListener("click", () => action("folder", {}, "已请求打开结果文件夹。"));
cancel.addEventListener("click", () => action("cancel", {}, "已提交取消请求。"));
byId("retry-run").addEventListener("click", () => action("retry", {}, "已重新提交。"));

byId("history-open").addEventListener("click", () => {
  byId("history-dialog").showModal();
  byId("history-filter").focus();
});
byId("history-close").addEventListener("click", () => byId("history-dialog").close());
function filterHistory() {
  runList.scrollTop = 0;
  renderHistory();
}
byId("history-filter").addEventListener("input", filterHistory);
byId("history-model").addEventListener("change", filterHistory);
compactLayout.addEventListener("change", () => showSettings(!compactLayout.matches || (!runs.length && page === "single")));
byId("toggle-settings").addEventListener("click", () => showSettings(byId("settings-panel").hidden));
byId("run-picker").addEventListener("change", event => inspectRun(runs.find(run => run.id === event.target.value)));
byId("base-picker").addEventListener("change", event => {
  baseline = runs.find(run => run.id === event.target.value) || null;
  selectRun(selected);
});
byId("swap-runs").addEventListener("click", () => {
  const next = baseline;
  baseline = selected;
  inspectRun(next);
});
document.querySelectorAll("[data-page]").forEach(button => button.addEventListener("click", () => showPage(button.dataset.page)));

async function checkModel() {
  if (!field("input_dir").value.trim()) {
    message("model-note", "请选择模型输入目录，或从待算模型列表选择示例。", true);
    field("input_dir").focus();
    return;
  }
  if (ChronoModels.mismatch() && !await ChronoModels.switchTo(field("input_dir").value.trim())) return;
  byId("model-details").open = true;
  const revisionAtStart = modelRevision;
  const button = byId("check-model");
  button.disabled = true;
  clearFormError();
  message("model-note", "正在核对运动、网格与夹口…");
  try {
    const settings = readForm();
    const info = await request("/api/model/check", settings);
    if (revisionAtStart !== modelRevision) return;
    const spans = ChronoModels.flexible(info.model).map(span => {
      const peak = info.distances[span.id];
      return `${ChronoModels.spanName(info.model, span.id)} 最大夹口直距 ${peak.mm.toFixed(2)} mm（F${peak.frame}）${peak.mm > settings.lengths[span.id] ? "，超过自由长度" : ""}`;
    });
    const mesh = info.planned_elements ? `，预计每段 ${info.planned_elements} 个梁单元` : "";
    message("model-note", [`运动与网格一致。模型 F${info.first}–${info.last}，起始积分频率 ${rateFormat.format(info.rate)} Hz${mesh}`,
      `${info.parts} 个结构件，${info.fixtures} 个夹具`, `本次统计 F${info.first}–${info.checked_until}`, ...spans].join("\n"));
  } catch (error) {
    if (revisionAtStart === modelRevision) message("model-note", error.message, true);
  } finally { button.disabled = false; }
}
byId("check-model").addEventListener("click", checkModel);
byId("choose-model").addEventListener("click", async event => {
  const button = event.currentTarget;
  const revisionAtStart = ++modelRevision;
  button.disabled = true;
  byId("check-model").disabled = true;
  message("model-note", "请在系统窗口中选择输入目录。");
  try {
    const result = await request("/api/model/choose", {});
    if (modelRevision !== revisionAtStart) return;
    message("model-note", "");
    if (result.path) {
      field("input_dir").value = result.path;
      updateForm();
      await checkModel();
    }
  } catch (error) { if (modelRevision === revisionAtStart) message("model-note", error.message, true); }
  finally { button.disabled = byId("check-model").disabled = false; }
});

if (window.ChronoBatch && window.ChronoReview && window.ChronoViewer && window.ChronoCurves && window.ChronoModels) {
  ChronoModels.setup();
  ChronoBatch.init({ request, readForm: () => { clearFormError(); return readForm(); }, refresh, selectRun: inspectRun });
  ChronoReview.init({ request, swap: () => byId("swap-runs").click() });
  refresh();
  setInterval(refresh, 1800);
} else {
  byId("update-note").hidden = false;
  text(byId("scene-notice"), "界面组件未载入，请重启本机求解器后刷新页面。");
}
