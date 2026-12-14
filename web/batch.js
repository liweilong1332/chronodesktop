"use strict";

window.ChronoBatch = (() => {
  let axes = [], draftModel, resultModel, resultBatch, resultAxes = [];
  const young = { key: "young", name: "统一弹性模量 E", unit: "MPa", example: "0.8, 3.2, 5" };
  const lengthAxes = model => ChronoModels.flexible(model).map((span, index) => ({
    key: `length-${index}`, name: ChronoModels.spanName(model, span.id), unit: "mm", span: span.id,
    example: [1, 1.05, 1.1].map(scale => Number((span.length_mm * scale).toFixed(3))).join(", "),
  }));
  const metrics = [
    { key: "min_radius_mm", label: "最小弯曲半径", unit: "mm", digits: 2, min: true },
    { key: "max_tension_n", label: "最大拉力", unit: "N", digits: 4 },
    { key: "min_structure_gap_mm", label: "最小净空", unit: "mm", digits: 2, min: true, clearance: true },
    { key: "interference_frames", label: "干涉帧数", unit: "帧", digits: 0, clearance: true },
  ];
  const states = { queued: "排队中", running: "计算中", complete: "已完成", failed: "失败", cancelling: "取消中", cancelled: "已取消" };
  const dateFormat = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  const numberPattern = /^[+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;
  const root = document.getElementById("batch-panel");
  const find = selector => root.querySelector(selector);
  const byId = name => find(`#batch-${name}`);
  const formField = name => document.querySelector(`#run-form [name="${name}"]`);
  let api;
  let runs = [];
  let queue;
  let online = false;
  let busy = false;
  let chosenId = "";
  let waitingForId = "";
  let groups = new Map();
  let visible = [];
  let tableKey = "";

  function axisMarkup({ key, name, unit, example }) {
    name = name.replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    return `<div class="scan-axis" data-axis="${key}">
      <div class="scan-label"><label for="batch-${key}-mode">${name} <small>${unit}</small></label><span id="batch-${key}-count"></span></div>
      <select id="batch-${key}-mode" aria-label="${name}输入方式">
        <option value="current">沿用设置</option><option value="list">数值列表</option><option value="range">起止与步长</option>
      </select>
      <div class="scan-current" id="batch-${key}-current"></div>
      <input id="batch-${key}-list" aria-label="${name}列表" type="text" placeholder="${example}" autocomplete="off" hidden>
      <div id="batch-${key}-range" class="scan-range" hidden>
        ${["起始", "截止", "步长"].map(label => `<input type="number" step="any" aria-label="${name}${label}" placeholder="${label}">`).join("")}
      </div>
    </div>`;
  }

  function init(callbacks) {
    if (!root || api) return;
    api = callbacks;
    root.innerHTML = `
      <section class="scan-config" aria-labelledby="batch-title">
        <div class="scan-bar">
          <h2 id="batch-title">批量参数扫描</h2>
          <div class="scan-actions"><span id="batch-queue" role="status"></span><button type="button" id="batch-pause" class="button secondary compact" disabled>暂停队列</button></div>
        </div>
        <div class="scan-axes">${axes.map(axisMarkup).join("")}</div>
        <p class="hint" id="batch-context"></p>
        <div class="scan-bar scan-submit">
          <div><strong id="batch-preview" aria-live="polite"></strong><p class="hint" id="batch-help"></p></div>
          <button type="button" class="button primary" id="batch-submit" disabled>加入求解队列</button>
        </div>
        <p class="notification" role="status" id="batch-message" hidden></p>
      </section>
      <section class="scan-results" aria-labelledby="batch-results-heading">
        <div class="scan-bar">
          <h2 id="batch-results-heading">批次结果</h2>
          <select id="batch-picker" aria-label="选择批次" hidden></select>
        </div>
        <p class="hint" id="batch-empty">提交批次后，在这里查看各组合的进度与线缆指标。</p>
        <div id="batch-results" hidden>
          <div class="scan-bar scan-progress">
            <div><strong id="batch-summary"></strong><progress id="batch-progress" aria-label="该批次已结束的组合占比" max="1" value="0"></progress></div>
            <div class="scan-actions">
              <button type="button" id="batch-retry" class="button secondary compact" hidden>重试失败项</button>
              <button type="button" id="batch-cancel" class="button danger compact" hidden>取消本批</button>
            </div>
          </div>
          <div class="scan-bar scan-tools">
            <div class="scan-actions">
              <select id="batch-span" aria-label="矩阵线段"></select>
              <select id="batch-order" aria-label="结果排序">
                <option value="index">按组合序号</option><option value="interference_frames">干涉帧数由少到多</option><option value="min_structure_gap_mm">净空由大到小</option>
                <option value="min_radius_mm">弯曲半径由大到小</option><option value="max_tension_n">最大拉力由小到大</option>
              </select>
            </div>
            <button type="button" id="batch-export" class="button secondary compact">导出表格 CSV</button>
          </div>
          <details id="batch-filters">
            <summary>按工程指标筛选<span id="batch-filter-count"></span></summary>
            <div class="scan-limits">
              ${metrics.map(metric => `<label>${metric.label} ${metric.min ? "≥" : "≤"} <small>${metric.unit}</small>
                <input type="number" step="${metric.digits ? "any" : "1"}" ${metric.key === "min_structure_gap_mm" ? "" : 'min="0"'} id="batch-${metric.key}" placeholder="不限"></label>`).join("")}
              <button type="button" class="button secondary compact" id="batch-clear">清空筛选</button>
            </div>
          </details>
          <p id="batch-definition" class="hint"></p>
          <div class="scan-table-wrap">
            <table aria-label="参数组合与计算结果">
              <thead><tr id="batch-head"></tr></thead>
              <tbody id="batch-body"></tbody>
            </table>
          </div>
          <p id="batch-filter-empty" class="hint" hidden>当前没有满足筛选条件的已完成算例。</p>
        </div>
      </section>`;
    bindControls();
    update({ runs: [], online: false });
  }

  function bindControls() {
    find(".scan-axes").addEventListener("input", preview);
    byId("submit").addEventListener("click", submit);
    byId("pause").addEventListener("click", () => operate(`/api/queue/${queue.paused ? "resume" : "pause"}`, {},
      result => result.paused ? "已暂停队列。正在计算的算例将继续至结束。" : "已继续队列。"));
    byId("cancel").addEventListener("click", () => {
      if (window.confirm("停止本批次正在运行和等待中的算例？已完成的结果会保留。")) {
        operate(`/api/batches/${chosenId}/cancel`, {}, result => `已请求停止 ${result.count} 个算例。`);
      }
    });
    byId("retry").addEventListener("click", () => operate(`/api/batches/${chosenId}/retry`, {},
      result => `已将 ${result.count} 个失败组合重新加入队列。`));
    byId("picker").addEventListener("change", event => {
      chosenId = event.target.value;
      waitingForId = "";
      clearLimits();
      renderResults();
    });
    byId("span").addEventListener("change", renderResults);
    byId("order").addEventListener("change", renderResults);
    byId("filters").addEventListener("input", renderResults);
    byId("clear").addEventListener("click", () => { clearLimits(); renderResults(); });
    byId("export").addEventListener("click", exportCSV);
    byId("body").addEventListener("click", event => {
      const button = event.target.closest("button");
      const run = runs.find(item => item.id === button?.dataset.id);
      if (!run) return;
      if (button.dataset.do === "view") api.selectRun(run);
      if (button.dataset.do === "cancel") operate(`/api/runs/${run.id}/cancel`, {}, () => `已请求取消组合 ${run.batch_index}。`);
      if (button.dataset.do === "retry") operate(`/api/runs/${run.id}/retry`, {}, () => `组合 ${run.batch_index} 已重新加入队列。`);
    });
  }

  function axisValues({ key, name, span, unit }, max) {
    const mode = byId(`${key}-mode`).value;
    const current = byId(`${key}-current`);
    const list = byId(`${key}-list`);
    const range = byId(`${key}-range`);
    const length = span ? ChronoModels.length(span) : null;
    const materials = span ? null : ChronoModels.values().materials;
    const modulus = cable => materials[cable.id].young_mpa || "—";
    const formValue = span ? length.value : draftModel.cables.map(modulus).join(" / ");
    current.title = span ? length.title : draftModel.cables.map(cable =>
      `${ChronoModels.cableName(draftModel, cable.id)} E ${modulus(cable)} ${unit}`).join("\n");
    current.hidden = mode !== "current";
    current.textContent = `${formValue || "—"} ${unit}`;
    list.hidden = mode !== "list";
    range.hidden = mode !== "range";
    const parse = value => {
      const parsed = Number(value);
      if (!numberPattern.test(value.trim()) || !Number.isFinite(parsed) || parsed <= 0) throw new Error(`${name} 需要大于 0 的数值。`);
      if (!Number.isFinite(Math.fround(parsed)) || Math.fround(parsed) === 0) throw new Error(`${name} 超出求解与回放支持的数值范围。`);
      return parsed;
    };
    let values;
    if (mode === "range") {
      const [start, end, step] = [...range.querySelectorAll("input")].map(input => parse(input.value));
      if (end < start) throw new Error(`${name} 截止值不能小于起始值。`);
      const tolerance = Math.min(step / 4, end * Number.EPSILON * 4);
      const count = Math.floor((end - start + tolerance) / step) + 1;
      if (!Number.isFinite(count) || count > max) throw new Error(`${name} 超出每批 ${max} 组上限，请增大步长。`);
      values = Array.from({ length: count }, (_, index) => {
        const value = start + step * index;
        if (index === 0) return start;
        if (Math.abs(value - end) <= tolerance) return end;
        return Math.min(end, Number(value.toPrecision(15)));
      });
    } else if (mode === "list") {
      values = list.value.trim().split(/\s*[,，;；]\s*|\s+/).map(parse);
    } else if (!span) return null;
    else values = [parse(String(ChronoModels.precise(length)))];
    if (new Set(values).size !== values.length) throw new Error(`${name} 含有重复值，请调整列表或步长。`);
    return values;
  }

  function preview() {
    const model = ChronoModels.model;
    if (!model) return;
    if (model !== draftModel) {
      draftModel = model;
      axes = [...lengthAxes(model), young];
      find(".scan-axes").innerHTML = axes.map(axisMarkup).join("");
      for (const axis of axes) if (axis.span) find(`[data-axis="${axis.key}"] label`).style.color = ChronoModels.color(model, axis.span);
    }
    const max = queue?.max_batch || 512;
    const data = { lengths: {} };
    const sizes = [];
    let error = "";
    for (const axis of axes) {
      const count = byId(`${axis.key}-count`);
      try {
        const values = axisValues(axis, max);
        if (!values) { count.textContent = "按各缆设置"; continue; }
        if (axis.span) data.lengths[axis.span] = values;
        else data.young = values;
        sizes.push(values.length);
        count.textContent = values.length > 1 ? `${values.length} 值 · ${values[0]} … ${values.at(-1)}` : "1 值";
      } catch (exception) {
        count.textContent = "待填写";
        error ||= exception.message;
      }
    }
    const total = sizes.reduce((count, size) => count * size, 1);
    if (total > max) error ||= `本次共 ${total} 组，请拆分为每批不超过 ${max} 组。`;
    const note = error || `${sizes.join(" × ")} = ${total} 个组合`;
    if (byId("preview").textContent !== note) byId("preview").textContent = note;
    byId("preview").classList.toggle("scan-error", Boolean(error));
    byId("submit").disabled = !online || !queue || busy || ChronoModels.busy || Boolean(error);
    const context = [model.name, formField("mode").selectedOptions[0].text,
      `截至 F${formField("until")?.value || "—"}`, `${formField("cycles")?.value || "—"} 轮`,
      formField("contact")?.checked ? "启用结构接触" : "无结构接触",
      formField("clearance")?.checked ? "检查净空" : "不检查净空"];
    byId("context").textContent = `其余参数沿用算例设置。${context.join(" · ")}`;
    byId("help").textContent = `列表用逗号分隔。按正步长取值至截止值以内。每批最多 ${max} 组。扫描 E 时覆盖所有线缆的弹性模量。`;
    return error ? null : { data, total };
  }

  function message(content, error = false) {
    const node = byId("message");
    node.hidden = !content;
    node.classList.toggle("error", error);
    node.textContent = content;
  }

  function submit() {
    const settings = preview();
    if (!settings || busy) return;
    let params;
    try {
      params = api.readForm();
    } catch (error) {
      message(`请检查算例设置。${error.message}`, true);
      return;
    }
    const { data, total } = settings;
    const details = params.output_sections || params.output_nodes || params.output_mesh;
    const warning = details ? "\n已启用详细文件导出，可能占用较多磁盘空间。" : "";
    if (total > 1 && !window.confirm(`将 ${total} 个组合加入求解队列？每个组合都会单独保存输入和结果。${warning}`)) return;
    operate("/api/batches", { params, ...data }, result => {
      waitingForId = result.batch_id;
      clearLimits();
      return `已加入 ${result.count} 个组合。${queue?.paused ? "队列已暂停，请点击继续队列。" : ""}`;
    });
  }

  async function operate(path, body, success) {
    if (!online || busy) return;
    busy = true;
    message("正在提交请求…");
    renderQueue();
    renderResults();
    try {
      const result = await api.request(path, body);
      message(success(result));
      await api.refresh();
    } catch (error) {
      message(error.message, true);
    } finally {
      busy = false;
      renderQueue();
      renderResults();
    }
  }

  function renderQueue() {
    preview();
    const pause = byId("pause");
    pause.disabled = !online || !queue || busy || (!queue.paused && !queue.pending);
    pause.textContent = queue?.paused ? "继续队列" : "暂停队列";
    let label = "本机求解器未连接";
    if (online && !queue) label = "请重启求解服务以启用批量扫描";
    if (online && queue) {
      if (queue.paused) label = queue.active_id ? "当前项结束后暂停" : "队列已暂停";
      else label = queue.active_id ? "计算中" : "队列空闲";
      if (queue.pending) label += ` · 等待 ${queue.pending} 组`;
    }
    if (byId("queue").textContent !== label) byId("queue").textContent = label;
  }

  function update(snapshot) {
    if (!api) return;
    online = snapshot.online;
    runs = snapshot.runs || [];
    queue = Number.isInteger(snapshot.queue?.max_batch) ? snapshot.queue : null;
    renderQueue();
    groups = new Map();
    for (const run of runs) {
      if (!run.batch_id) continue;
      if (!groups.has(run.batch_id)) groups.set(run.batch_id, new Map());
      const members = groups.get(run.batch_id);
      const previous = members.get(run.batch_index);
      if (!previous || previous.attempt < run.attempt) members.set(run.batch_index, run);
    }
    if (waitingForId && groups.has(waitingForId)) {
      chosenId = waitingForId;
      waitingForId = "";
    }
    if (!groups.has(chosenId)) chosenId = groups.keys().next().value || "";
    const picker = byId("picker");
    picker.hidden = !chosenId;
    const options = [...groups].map(([id, members]) => {
      const first = [...members.values()].reduce((earliest, run) => run.started_at < earliest.started_at ? run : earliest);
      const stamp = new Date(first.started_at);
      const title = first.params.name || (Number.isFinite(+stamp) ? dateFormat.format(stamp) : "批次");
      return new Option(`${first.model?.name || ""} · ${title} · ${first.batch_count} 组 · ${id.slice(0, 6)}`, id);
    });
    if (picker.length !== options.length || options.some((option, index) => option.value !== picker.options[index].value || option.text !== picker.options[index].text)) {
      picker.replaceChildren(...options);
    }
    picker.value = chosenId;
    renderResults();
  }

  function clearLimits() {
    for (const metric of metrics) byId(metric.key).value = "";
  }

  function resultValues(run, span) {
    const spans = span ? [span] : ChronoModels.flexible(run.model).map(line => line.id);
    const values = {};
    for (const metric of metrics) {
      const samples = spans.map(key => run.metrics?.[key]?.[metric.key]);
      const aggregate = metric.min ? Math.min : Math.max;
      values[metric.key] = run.status === "complete" && samples.length && samples.every(Number.isFinite) ? aggregate(...samples) : null;
    }
    return values;
  }

  function renderResults() {
    byId("results").hidden = !chosenId;
    byId("empty").hidden = Boolean(chosenId);
    if (!chosenId) return;
    const members = [...groups.get(chosenId).values()].sort((left, right) => left.batch_index - right.batch_index);
    const model = members[0].model;
    const compatible = ChronoModels.compatible(model, resultModel);
    if (chosenId !== resultBatch || !compatible) {
      const selected = compatible ? byId("span").value : "";
      resultBatch = chosenId;
      resultModel = model;
      resultAxes = [...lengthAxes(model), ...model.cables.map(cable => ({ name: `${ChronoModels.cableName(model, cable.id)} E`, unit: "MPa", cable:cable.id }))];
      byId("span").replaceChildren(new Option("全部活动段最不利值", ""),
        ...ChronoModels.flexible(model).map(span => new Option(ChronoModels.spanName(model, span.id), span.id)));
      byId("span").value = selected;
      const headings = [{ name:"序号" }, ...resultAxes, ...metrics, { name:"状态" }, { name:"操作" }];
      byId("head").replaceChildren(...headings.map(item => {
        const cell = document.createElement("th");
        cell.scope = "col";
        cell.textContent = item.name || item.label;
        if (item.unit) {
          const unit = document.createElement("small");
          unit.textContent = item.unit;
          cell.append(unit);
        }
        return cell;
      }));
    }
    const counts = Object.fromEntries(Object.keys(states).map(status => [status, members.filter(run => run.status === status).length]));
    const finished = counts.complete + counts.failed + counts.cancelled;
    byId("summary").textContent = `已结束 ${finished}/${members.length} 组 · 完成 ${counts.complete} · 失败 ${counts.failed} · 取消 ${counts.cancelled}`;
    byId("progress").value = finished / members.length;
    byId("cancel").hidden = !(counts.queued || counts.running);
    byId("retry").hidden = !counts.failed;
    byId("cancel").disabled = byId("retry").disabled = busy || !online;
    const span = byId("span").value;
    const limits = metrics.filter(metric => byId(metric.key).value !== "" || !byId(metric.key).validity.valid);
    const valid = limits.every(metric => byId(metric.key).validity.valid);
    visible = members.map(run => ({ run, values: resultValues(run, span) })).filter(({ values }) => valid && limits.every(metric => {
      const value = values[metric.key];
      const bound = byId(metric.key).valueAsNumber;
      return value !== null && (metric.min ? value >= bound : value <= bound);
    }));
    const sort = metrics.find(metric => metric.key === byId("order").value);
    if (sort) visible.sort((left, right) => {
      const first = left.values[sort.key];
      const second = right.values[sort.key];
      if (first === null || second === null) return Number(first === null) - Number(second === null);
      return sort.min ? second - first : first - second;
    });
    byId("filter-count").textContent = limits.length ? ` · ${limits.length} 项 · 显示 ${visible.length}/${members.length} 组` : "";
    byId("definition").textContent = (!span ? "半径和结构净空取各活动段的最小值，拉力和干涉帧数取最大值。" : "")
      + "每组显示最近一次尝试。筛选使用未舍入值，条件所需数据缺失时不纳入。";
    byId("filter-empty").hidden = visible.length > 0;
    byId("filter-empty").textContent = valid ? "当前没有满足筛选条件的已完成算例。" : "请检查阈值。半径和拉力不能为负，干涉帧数需为非负整数。";
    byId("export").disabled = !visible.length;
    const key = JSON.stringify([online, busy, span, ...visible.map(({ run }) => [run.id, run.status, Math.round(run.progress * 100)])]);
    if (key === tableKey) return;
    tableKey = key;
    const body = byId("body");
    const focus = body.contains(document.activeElement) ? document.activeElement.dataset : null;
    const fragment = document.createDocumentFragment();
    for (const { run, values } of visible) fragment.append(buildRow(run, values));
    body.replaceChildren(fragment);
    if (focus) [...body.querySelectorAll("button")].find(button => button.dataset.id === focus.id && button.dataset.do === focus.do)?.focus({ preventScroll: true });
  }

  function axisValue(run, axis) {
    return axis.span ? ChronoModels.line(run.model, axis.span)?.length_mm : run.model.cables.find(item => item.id === axis.cable)?.young_mpa;
  }

  function buildRow(run, values) {
    const row = document.createElement("tr");
    const indexCell = row.insertCell();
    indexCell.textContent = run.attempt > 1 ? `${run.batch_index} ×${run.attempt}` : run.batch_index;
    indexCell.dataset.label = "组合";
    for (const axis of resultAxes) {
      const cell = row.insertCell();
      cell.dataset.label = `${axis.name} (${axis.unit})`;
      const value = axisValue(run, axis);
      cell.textContent = Number(value.toPrecision(7));
      cell.title = String(value);
    }
    for (const metric of metrics) {
      const cell = row.insertCell();
      cell.dataset.label = `${metric.label} (${metric.unit})`;
      const value = values[metric.key];
      if (value === null) cell.textContent = run.status === "complete" && metric.clearance ? "未检查" : "—";
      else {
        const tiny = value !== 0 && Math.abs(value) < .5 * 10 ** -metric.digits;
        cell.textContent = tiny ? String(Number(value.toPrecision(3))) : value.toFixed(metric.digits);
        cell.title = `${value} ${metric.unit}`;
        if (metric.clearance && (metric.min ? value < 0 : value > 0)) cell.className = "scan-error";
      }
    }
    const state = row.insertCell();
    state.textContent = run.status === "running" ? `${Math.round(run.progress * 100)}%` : states[run.status];
    state.dataset.status = run.status;
    const actions = row.insertCell();
    function add(label, action) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "scan-link";
      button.dataset.id = run.id;
      button.dataset.do = action;
      button.textContent = label;
      button.setAttribute("aria-label", `${label}组合 ${run.batch_index}`);
      button.disabled = action !== "view" && (!online || busy);
      actions.append(button);
    }
    add("查看", "view");
    if (["queued", "running"].includes(run.status)) add("取消", "cancel");
    if (["failed", "cancelled"].includes(run.status)) add("重试", "retry");
    return row;
  }

  function exportCSV() {
    const lines = [["组合序号", "尝试次数", "状态", "线段", ...resultAxes.map(axis => `${axis.name} (${axis.unit})`), ...metrics.map(metric => `${metric.label} (${metric.unit})`), "算例 ID"]];
    for (const { run, values } of visible) {
      lines.push([run.batch_index, run.attempt, states[run.status], byId("span").selectedOptions[0].textContent,
        ...resultAxes.map(axis => axisValue(run, axis)), ...metrics.map(metric => values[metric.key] ?? (run.status === "complete" && metric.clearance ? "未检查" : "")), run.id]);
    }
    const quote = value => typeof value !== "string" ? value : `"${/^[=+@-]/.test(value) ? "'" : ""}${value.replaceAll('"', '""')}"`;
    const text = lines.map(line => line.map(quote).join(",")).join("\r\n");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["\uFEFF", text], { type: "text/csv;charset=utf-8" }));
    link.download = `Chrono_${chosenId.slice(0, 8)}_${byId("span").value || "all"}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 5000);
  }

  return { init, update, preview };
})();
