"use strict";

window.ChronoReview = (() => {
  const get = id => document.getElementById(id);
  const metrics = [
    { key: "length_mm", name: "自由长度", unit: "mm", digits: 2 },
    { key: "min_radius_mm", name: "最小弯曲半径", unit: "mm", digits: 2, curve: "radius" },
    { key: "max_tension_n", name: "最大截面拉力", unit: "N", digits: 4, curve: "max_fx", color: "fx" },
    { key: "min_axial_force_n", name: "最小轴力", unit: "N", digits: 4, curve: "min_fx", color: "fx" },
    { key: "min_structure_gap_mm", name: "最小采样净空", unit: "mm", digits: 2, curve: "gap", warn: value => value < 0 },
    { key: "interference_frames", name: "结构干涉", unit: "帧", digits: 0, curve: "gap", warn: value => value > 0 },
  ];
  const summaries = new Map();
  const range = get("seek");
  const cycle = get("goto-cycle");
  const source = get("goto-frame");
  const events = get("events");
  const switcher = document.querySelector(".span-switch");
  const segmentName = id => ChronoModels.spanName(current?.model, id);
  const frameName = point => `第 ${point.cycle} 轮 F${point.frame}`;
  function format(value, digits) {
    if (!Number.isFinite(value)) return "—";
    const tiny = value !== 0 && Math.abs(value) < 0.5 * 10 ** -digits;
    return (tiny ? String(Number(value.toPrecision(3))) : value.toFixed(digits)).replace("-", "−");
  }
  let api, current, reference, data, baseData, selectionKey;
  let span, lines = [];
  let index = 0;
  let animation = 0;
  let delayedJump;

  function fetchSummary(id) {
    if (!summaries.has(id)) {
      if (summaries.size >= 4) summaries.delete(summaries.keys().next().value);
      const pending = api.request(`/api/runs/${id}/analysis`).catch(error => {
        if (summaries.get(id) === pending) summaries.delete(id);
        throw error;
      });
      summaries.set(id, pending);
    }
    return summaries.get(id);
  }

  function note(message, color) {
    get("point-note").hidden = !message;
    get("point-note").querySelector("span").textContent = message || "";
    get("point-replay").hidden = !color || !current?.replay_modes?.includes(color);
    get("point-replay").dataset.color = color || "";
  }

  function notice(message, retry = false) {
    get("viewer-placeholder").hidden = !message;
    get("scene-notice").textContent = message;
    get("preview-model").hidden = Boolean(current) || !ChronoModels.model;
    get("retry-analysis").hidden = !retry;
    for (const id of ["viewer", "timeline", "curves"]) get(id).hidden = Boolean(message);
    get("replay-here").disabled = Boolean(message);
    if (message) get("clearance-panel").hidden = true;
  }

  function select(run, base, connected) {
    const key = `${run?.id}/${run?.status}/${base?.id}/${connected}`;
    if (selectionKey === key) return;
    const changed = current?.id !== run?.id || current?.status !== run?.status;
    current = run;
    reference = base;
    selectionKey = key;
    pause();
    if (changed) {
      data = null;
      index = 0;
      lines = ChronoModels.flexible(current?.model);
      const keep = lines.some(line => line.id === span);
      if (!keep) span = lines[0]?.id;
      switcher.replaceChildren(...lines.map(line => {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.span = line.id;
        button.textContent = ChronoModels.spanName(current.model, line.id);
        button.title = `${line.id} · ${ChronoModels.anchorName(current.model, line.from)} → ${ChronoModels.anchorName(current.model, line.to)}`;
        button.setAttribute("aria-pressed", String(line.id === span));
        button.onclick = () => { setSpan(line.id); if (data) ChronoViewer.focus(span); };
        return button;
      }));
      ChronoViewer.clear();
      ChronoCurves.update({id: null});
    }
    baseData = null;
    drawMetrics();
    if (!current || current.status !== "complete") {
      const status = { queued: "算例已排队", running: "正在求解，完成后自动加载三维结果", cancelling: "正在取消求解",
        failed: "计算未完成，请查看运行日志", cancelled: "本次计算已取消" };
      notice(status[current?.status] || "运行求解或试算后，可在这里查看三维回放。");
      return;
    }
    if (!connected && !data) {
      notice("等待重新连接本机求解器…");
      return;
    }
    if (!data) notice("正在读取算例的保存帧与极值…");
    if (connected) void load(key);
  }

  async function load(key) {
    const base = reference && fetchSummary(reference.id);
    const [result, comparison] = await Promise.allSettled([fetchSummary(current.id), base]);
    if (key !== selectionKey) return;
    if (result.status === "rejected") {
      notice(`无法读取算例。${result.reason.message}`, true);
      get("metrics-hint").textContent = "仅显示已归档的汇总值，暂时无法定位。";
      return;
    }
    const first = !data;
    data = result.value;
    baseData = comparison.value;
    if (first) {
      index = Math.max(0, data.frames.findIndex(point => point.cycle === 1 && point.frame === current.model.motion.reference_frame));
      source.min = current.model.motion.start_frame;
      source.max = current.model.motion.end_frame;
      const rounds = [...new Set(data.frames.map(point => point.cycle))];
      cycle.replaceChildren(...rounds.map(round => new Option(`第 ${round} 轮`, round)));
      range.max = data.frames.length - 1;
      range.disabled = get("play-motion").disabled = data.frames.length < 2;
    }
    notice("");
    if (first) setSpan(span);
    else {
      drawMetrics();
      refreshScale();
      updateCurves();
    }
    if (comparison.status === "rejected") get("metrics-hint").textContent += ` 基准时序无法加载。${comparison.reason.message}`;
    if (delayedJump?.id === current.id) jumpMetric(delayedJump.span, delayedJump.metric, false);
    delayedJump = null;
  }

  function drawMetrics() {
    const table = get("metrics-section");
    table.hidden = !current?.metrics || !lines.length;
    drawPairs();
    if (table.hidden) return;
    const comparing = Boolean(reference);
    const aggregate = !comparing && lines.length > 1;
    const columns = comparing ? ["指标", "基准", "当前", "变化"] : ["指标", ...(aggregate ? ["最不利"] : []), ...lines.map(line => segmentName(line.id))];
    const header = document.createElement("tr");
    columns.forEach((name, col) => {
      const cell = document.createElement("th");
      cell.scope = "col";
      cell.textContent = name;
      if (!comparing && col > Number(aggregate)) cell.style.setProperty("--span", ChronoModels.color(current.model, lines[col - 1 - Number(aggregate)].id));
      header.append(cell);
    });
    get("metric-head").replaceChildren(header);
    get("metrics-title").textContent = comparing ? `${segmentName(span)} 全程对比` : "全程线缆指标";
    const rows = document.createDocumentFragment();
    for (const metric of metrics) {
      const row = document.createElement("tr");
      const title = document.createElement("th");
      title.scope = "row";
      title.append(metric.name);
      const unit = document.createElement("small");
      unit.textContent = ` ${metric.unit}`;
      title.append(unit);
      row.append(title);
      const values = [];
      const ids = comparing ? [span, span] : lines.map(line => line.id);
      if (aggregate) {
        const value = id => current.metrics[id]?.[metric.key];
        const worst = metric.key !== "length_mm" && ids.every(id => Number.isFinite(value(id))) && ids.reduce((first, second) =>
          (metric.key.startsWith("min_") ? value(first) <= value(second) : value(first) >= value(second)) ? first : second);
        ids.unshift(worst || null);
      }
      for (const [position, line] of ids.entries()) {
        const col = position + 1;
        const cell = row.insertCell();
        if (!line) { cell.textContent = "—"; continue; }
        const isBase = comparing && col === 1;
        const result = isBase ? reference : current;
        const value = result.metrics?.[line]?.[metric.key];
        values.push(value);
        const point = (isBase ? baseData : data)?.[line]?.extrema?.[metric.key];
        const label = format(value, metric.digits);
        if (point) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "metric-jump";
          button.dataset.metric = metric.key;
          button.dataset.line = line;
          button.textContent = label;
          button.title = `${isBase ? "切换到基准并" : ""}定位${frameName(point)}`;
          button.setAttribute("aria-label", `${columns[col]} ${metric.name} ${label} ${metric.unit}，${button.title}`);
          button.addEventListener("click", () => jumpMetric(line, metric, isBase));
          cell.append(button);
        } else cell.textContent = label;
        if (Number.isFinite(value) && metric.warn?.(value)) cell.className = "invalid-gap";
        if (aggregate && !position) {
          cell.classList.add("worst");
          const owner = document.createElement("small");
          owner.textContent = segmentName(line);
          cell.append(owner);
        }
      }
      if (comparing) {
        const diff = values[1] - values[0];
        const tiny = diff && Math.abs(diff) < 0.5 * 10 ** -metric.digits;
        row.insertCell().textContent = !values.every(Number.isFinite) ? "—" : tiny ? "≈0" :
          (diff > 0 ? "+" : "") + format(diff, metric.digits);
      }
      rows.append(row);
    }
    for (const item of data?.[span]?.diagnostics || []) {
      const row = document.createElement("tr");
      const title = document.createElement("th");
      title.scope = "row";
      title.textContent = `${segmentName(span)} · ${item.label} ${item.unit}`;
      row.append(title);
      const base = baseData?.[span]?.diagnostics?.find(point => point.key === item.key);
      for (const point of comparing ? [base, item] : [item]) {
        const cell = row.insertCell();
        if (!comparing) cell.colSpan = columns.length - 1;
        if (!point) { cell.textContent = "—"; continue; }
        const button = document.createElement("button");
        button.type = "button";
        button.className = "metric-jump";
        button.textContent = format(point.value, 4);
        button.dataset.diagnostic = item.key;
        button.title = `定位${frameName(point)}`;
        button.onclick = () => jumpMetric(span, { key:item.key, diagnostic:true }, point === base);
        cell.append(button);
      }
      if (comparing) row.insertCell().textContent = base ? format(item.value - base.value, 4) : "—";
      rows.append(row);
    }
    get("metric-rows").replaceChildren(rows);
    let hint = data ? "点数值定位。负净空表示采样干涉。" : "正在读取极值位置…";
    if (data && !data[span].clearance) hint = data[span].warning || (current.model.parts?.length ? "无逐帧净空数据。启用净空检查后可定位干涉。" : "模型无结构件，未评定结构净空。");
    if (reference) {
      hint += " 变化量为当前减基准。";
      if (data && baseData && (baseData.frames.length !== data.frames.length || baseData.frames.at(-1).time_s !== data.frames.at(-1).time_s)) {
        hint += " 两组运动范围不同，请核对采样范围。";
      }
      if (current.input_digest && reference.input_digest && current.input_digest !== reference.input_digest) hint += " 两组模型输入文件不同。";
    }
    get("metrics-hint").textContent = hint;
  }

  function drawPairs() {
    const fixed = Object.entries(current?.fixed || {}).map(([id, item]) => ({...item, from:id, fixed:true}));
    const pairs = [...(current?.pairs || []), ...fixed].sort((first, second) => (first.gap_mm ?? Infinity) - (second.gap_mm ?? Infinity));
    get("pair-section").hidden = !pairs.length || !data;
    if (!data) return;
    get("pair-list").replaceChildren(...pairs.map(pair => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = pair.interference_frames ? "jump-link invalid-gap" : "jump-link";
      const title = `${segmentName(pair.from)} / ${pair.fixed ? pair.part || "结构" : segmentName(pair.to)}`;
      if (!Number.isFinite(pair.gap_mm)) {
        button.disabled = true;
        button.textContent = `${title} · ${pair.fixed ? "无有效净空采样" : "位于相邻排除区，无有效采样"}`;
        return button;
      }
      button.append(`${title} · ${frameName(pair)} · 干涉 ${pair.interference_frames} 帧`);
      const gap = document.createElement("strong");
      gap.textContent = `${format(pair.gap_mm, 3)} mm`;
      button.append(gap);
      const target = data.frames.findIndex(point => point.cycle === pair.cycle && point.frame === pair.frame);
      button.disabled = target < 0;
      button.onclick = () => {
        const active = lines.find(line => [pair.from, pair.to].includes(line.id));
        if (active) setSpan(active.id);
        seekPoint(target, { ...pair, color: "span", value: pair.gap_mm, unit: "mm", label: `${title} 最小净空`, assembly: true });
        ChronoViewer.focus(pair.fixed ? pair.from : "overview", "span");
      };
      return button;
    }));
  }

  function jumpMetric(line, metric, isBase) {
    if (isBase) {
      delayedJump = { id: reference.id, span: line, metric };
      api.swap();
      return;
    }
    const point = metric.diagnostic ? data?.[line].diagnostics?.find(item => item.key === metric.key) : data?.[line].extrema[metric.key];
    if (!point) return;
    if (span !== line) setSpan(line);
    if (metric.diagnostic) {
      seekPoint(point.index, { ...point, color: "span" });
      ChronoCurves.setMetric(metric.key, point);
      return;
    }
    if (metric.key === "interference_frames") return jumpEvent(0);
    seekPoint(point.index, { ...point, color: metric.color || "span", label: metric.name, unit: metric.unit });
    ChronoCurves.setMetric(metric.curve, point);
  }

  function setSpan(line) {
    span = line;
    for (const button of switcher.children) button.setAttribute("aria-pressed", String(button.dataset.span === span));
    drawMetrics();
    if (!data) return;
    const intervals = data[span].intervals;
    get("event-nav").hidden = !intervals.length;
    const track = document.createDocumentFragment();
    const choices = intervals.map((interval, order) => {
      const bar = document.createElement("i");
      bar.style.left = `${interval.start_index * 100 / Math.max(1, data.frames.length - 1)}%`;
      bar.style.width = `${(interval.end_index - interval.start_index + 1) * 100 / data.frames.length}%`;
      track.append(bar);
      const end = interval.end !== interval.start ? `–${interval.end}` : "";
      return new Option(`${order + 1}/${intervals.length}　轮 ${interval.cycle} · F${interval.start}${end}`, order);
    });
    events.replaceChildren(new Option(`${intervals.length} 个干涉区间`, ""), ...choices);
    events.options[0].disabled = true;
    get("interval-track").replaceChildren(track);
    get("timeline-caption").textContent = intervals.length ? `${segmentName(span)} 红色标记为干涉区间` :
      `${segmentName(span)} ${data[span].clearance ? "未检出结构干涉" : data[span].warning ? "净空数据异常" : "未检查结构净空"}`;
    drawFrame(index);
  }

  function drawClearance() {
    const line = data[span];
    const entry = line.clearance?.[index];
    const panel = get("clearance-panel");
    panel.hidden = !entry;
    if (!entry) return;
    panel.classList.toggle("is-hit", entry.interference);
    get("clearance-title").textContent = `${segmentName(span)} · ${entry.interference ? "结构干涉" : "当前净空"}`;
    get("clearance-gap").textContent = `${format(entry.value, 2)} mm`;
    const from = ChronoModels.anchorName(current.model, ChronoModels.line(current.model, span).from);
    const arc = Number.isFinite(entry.arc_mm) ? `距 ${from} 沿线 ${entry.arc_mm.toFixed(1)} mm` : "";
    get("clearance-detail").textContent = [entry.part, arc, entry.crossing ? "中心线穿越" : ""].filter(Boolean).join(" · ");
    const worst = line.extrema.min_structure_gap_mm;
    get("worst-gap").textContent = `最小净空 ${format(worst.value, 2)} mm · ${frameName(worst)} ↗`;
    const active = line.intervals.findIndex(item => item.start_index <= index && item.end_index >= index);
    events.value = active < 0 ? "" : String(active);
    get("prev-event").disabled = !line.intervals.some(item => item.end_index < index);
    get("next-event").disabled = !line.intervals.some(item => item.start_index > index);
  }

  function jumpEvent(number) {
    const item = data?.[span].intervals[number];
    if (!item) return;
    seekPoint(item.index, { ...item, label: `区间 ${number + 1} 最小净空`, unit: "mm", color: "span" });
    ChronoCurves.setMetric("gap", item);
  }

  function refreshScale() {
    if (!data) return;
    const limit = id => Math.max(0, get(id).valueAsNumber) || null;
    const { cycle, frame } = data.frames[index];
    ChronoViewer.update({id: current.id, model: current.model, cycle, frame, baselineId: reference?.id,
      fxLimit: limit("replay-fx-limit"), mzLimit: limit("replay-mz-limit")});
  }

  function updateCurves() {
    const segment = ChronoModels.line(current.model, span);
    ChronoCurves.update({id:current.id, baseId:baseData ? reference.id : null, span, segment: { name:ChronoModels.spanName(current.model, span),
      from:ChronoModels.anchorName(current.model, segment.from), to:ChronoModels.anchorName(current.model, segment.to) }, index, analysis:data, baseAnalysis:baseData});
  }

  function drawFrame(next) {
    if (!data) return;
    index = Math.max(0, Math.min(data.frames.length - 1, next));
    const point = data.frames[index];
    range.value = index;
    range.setAttribute("aria-valuetext", frameName(point));
    cycle.value = point.cycle;
    source.value = point.frame;
    get("prev-frame").disabled = index === 0;
    get("next-frame").disabled = index === data.frames.length - 1;
    get("time-label").textContent = `${point.time_s.toFixed(2)} / ${data.frames.at(-1).time_s.toFixed(2)} s`;
    get("time-count").textContent = `${index + 1} / ${data.frames.length}`;
    const samples = data[span].frame_metrics;
    get("frame-metrics").hidden = !samples;
    if (samples) {
      get("frame-segment").textContent = `${segmentName(span)} · 本帧`;
      get("frame-radius").textContent = `${format(samples.radius[index], 2)} mm`;
      get("frame-force").textContent = `${format(samples.min_fx[index], 4)} ～ ${format(samples.max_fx[index], 4)} N`;
    }
    note("");
    drawClearance();
    refreshScale();
    updateCurves();
  }

  function seekPoint(next, point) {
    if (!data?.frames[next]) return;
    pause();
    drawFrame(next);
    const saved = data.frames[index];
    const section = !point.isBase && point.element ? {element: point.element, eta: point.eta} : undefined;
    ChronoViewer.focus(span, point.color, section);
    const value = Number.isFinite(point.value) ? ` ${Number(point.value.toPrecision(5))} ${point.unit || ""}` : "";
    const original = point.frame !== saved.frame ? `源帧 F${point.frame}，最近回放帧 F${saved.frame}` : `F${saved.frame}`;
    const arc = section ? ` · 参考弧长 ${point.arc_mm.toFixed(1)} mm` : "";
    note(`${point.assembly ? "" : segmentName(span) + " "}${point.label || ""}${value} · 第 ${saved.cycle} 轮 ${original}${arc}`, point.assembly ? null : point.color);
    const scene = get("viewer").getBoundingClientRect();
    if (scene.bottom < 80 || scene.top > window.innerHeight) get("viewer").scrollIntoView({block:"start"});
  }

  function pose() {
    if (!data) return {};
    const {cycle, frame} = data.frames[index];
    return {cycle, frame, view: span};
  }

  function pause() {
    if (animation) cancelAnimationFrame(animation);
    animation = 0;
    get("play-motion").textContent = "播放";
  }

  function togglePlay() {
    if (!data || data.frames.length < 2) return;
    if (animation) return pause();
    if (index === data.frames.length - 1) drawFrame(0);
    get("play-motion").textContent = "暂停";
    let last = performance.now();
    let target = data.frames[index].time_s;
    function tick(now) {
      target += Math.max(0, now - last) * Number(get("play-speed").value) / 1000;
      last = now;
      let next = index;
      while (next + 1 < data.frames.length && data.frames[next + 1].time_s <= target) next++;
      if (next !== index) drawFrame(next);
      if (next === data.frames.length - 1) pause();
      else animation = requestAnimationFrame(tick);
    }
    animation = requestAnimationFrame(tick);
  }

  function seekNumber() {
    if (!data) return;
    pause();
    const round = Number(cycle.value), target = source.valueAsNumber;
    const first = data.frames.findIndex(point => point.cycle === round);
    const last = data.frames.findLastIndex(point => point.cycle === round);
    const nearest = Number.isFinite(target) ? Math.round(target) : data.frames[first].frame;
    drawFrame(Math.min(last, Math.max(first, first + nearest - data.frames[first].frame)));
    if (data.frames[index].frame !== target) note(`第 ${round} 轮保存范围 F${data.frames[first].frame}–F${data.frames[last].frame}，已跳转到 F${data.frames[index].frame}。`);
  }

  function init(options) {
    api = options;
    ChronoCurves.init({onSeek: seekPoint});
    get("retry-analysis").onclick = () => { notice("重新读取中…"); void load(selectionKey); };
    range.addEventListener("pointerdown", pause);
    range.addEventListener("input", () => { pause(); drawFrame(range.valueAsNumber); });
    get("play-motion").onclick = togglePlay;
    get("prev-frame").onclick = () => { pause(); drawFrame(index - 1); };
    get("next-frame").onclick = () => { pause(); drawFrame(index + 1); };
    get("prev-event").onclick = () => jumpEvent(data[span].intervals.findLastIndex(item => item.end_index < index));
    get("next-event").onclick = () => jumpEvent(data[span].intervals.findIndex(item => item.start_index > index));
    get("worst-gap").onclick = () => jumpMetric(span, metrics.find(metric => metric.key === "min_structure_gap_mm"), false);
    events.onchange = () => jumpEvent(Number(events.value));
    source.onfocus = pause;
    cycle.onchange = source.onchange = seekNumber;
    source.onkeydown = event => { if (event.key === "Enter") source.blur(); };
    get("viewer").addEventListener("spanchange", event => {
      if (lines.some(item => item.id === event.detail.span) && event.detail.span !== span) setSpan(event.detail.span);
    });
    document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });
    document.addEventListener("keydown", event => {
      if (!data || get("single-panel").hidden || get("history-dialog").open || event.altKey || event.metaKey || event.ctrlKey) return;
      if (event.target.closest("button, input, select, textarea, summary, a, [contenteditable]")) return;
      if (event.code === "Space") togglePlay();
      else if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
        pause();
        drawFrame(index + (event.key === "ArrowLeft" ? -1 : 1));
      } else return;
      event.preventDefault();
    });
  }

  return { init, select, pose, pause, refreshScale };
})();
