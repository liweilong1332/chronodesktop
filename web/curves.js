"use strict";

window.ChronoCurves = (() => {
  const standard = {
    radius: ["最小弯曲半径", "mm", "min"],
    gap: ["最小采样结构净空", "mm", "min"],
    fixture_gap: ["最小采样夹具净空", "mm", "min"],
    max_fx: ["最大轴力 Fx", "N", "max"],
    min_fx: ["最小轴力 Fx", "N", "min"],
    mz: ["最大绝对弯矩 |Mz|", "mN·m", "max"],
    start_force: ["起点夹口反力", "N", "max"],
    end_force: ["终点夹口反力", "N", "max"],
    arc_fx: ["轴力 Fx", "N", "abs"],
    arc_fy: ["剪力 Fy", "N", "abs"],
    arc_fz: ["剪力 Fz", "N", "abs"],
    arc_mx: ["扭矩 Mx", "mN·m", "abs"],
    arc_my: ["弯矩 My", "mN·m", "abs"],
    arc_mz: ["弯矩 Mz", "mN·m", "abs"],
  };
  let definitions = standard;
  const cache = new Map();
  const profile = () => metric.startsWith("arc_");
  const stepCurve = () => metric.startsWith("step_");
  const sampledContact = () => /^(rigid_contact|cable_contact|fixture_contact|fixture_friction)_/.test(metric);
  const stepName = point => point.step === 0 ? "初态" : `第 ${point.step} 步开始`;
  const gapSurface = () => metric === "fixture_gap" ? "fixture" : metric === "gap" ? "structure" : undefined;
  const label = (key = metric) => {
    if (key === "start_force" && state.segment?.from) return `${state.segment.from}夹口反力`;
    if (key === "end_force" && state.segment?.to) return `${state.segment.to}夹口反力`;
    return definitions[key][0];
  };
  const unit = () => definitions[metric][1];
  const color = () => metric.endsWith("fx") ? "fx" : metric.endsWith("mz") ? "mz" : "span";
  const currentPose = () => state.analysis?.frames[state.index];
  const bound = (value, low, high) => Math.min(high, Math.max(low, value));
  const compact = (value, digits = 4) => {
    if (value && (Math.abs(value) >= 1e6 || Math.abs(value) < 10 ** -digits)) return value.toExponential(2);
    return String(Number(value.toFixed(digits)));
  };
  let root, controls, chart, guide, callbacks, observer;
  let state = {};
  let metric = "radius", timeKey = "radius", arcKey = "arc_fx";
  let active, baseline, scales, zoom, peak, drag, hover, selection, loading;
  let shownKey, requestedKey, focusPoint, failedKey;
  const find = selector => root.querySelector(selector);

  function init(options = {}) {
    callbacks = options;
    root = document.getElementById("curves");
    root.innerHTML = `
      <div class="curve-head">
        <h3>结果曲线</h3>
        <div class="curve-tools">
          <div class="curve-group" role="group" aria-label="曲线类型">
            <button type="button" data-profile="false">时程</button>
            <button type="button" data-profile="true">沿线</button>
          </div>
          <select class="curve-metric" aria-label="曲线指标"></select>
          <button type="button" class="curve-reset" disabled>重置缩放</button>
        </div>
      </div>
      <div class="curve-alert"><p class="curve-message" role="status"></p><button class="button compact curve-retry" type="button" hidden>重试曲线</button></div>
      <div class="curve-content" hidden>
        <div class="curve-meta">
          <div class="curve-legend">
            <span class="curve-active"></span><span class="curve-base">基准</span><span class="curve-now">回放位置</span>
          </div>
          <button type="button" class="curve-peak"></button>
        </div>
        <div class="curve-graph">
          <canvas class="curve-series" aria-hidden="true"></canvas>
          <canvas class="curve-guide" tabindex="0" role="img" aria-describedby="curve-help"></canvas>
        </div>
        <div class="curve-data"><span></span><strong></strong><span class="curve-base-value"></span></div>
        <p id="curve-help" class="curve-help"></p>
      </div>`;
    controls = find(".curve-metric");
    chart = find(".curve-series");
    guide = find(".curve-guide");
    root.querySelectorAll("[data-profile]").forEach(button => {
      button.addEventListener("click", () => setMetric(button.dataset.profile === "true" ? arcKey : timeKey));
    });
    controls.addEventListener("change", () => setMetric(controls.value));
    find(".curve-retry").addEventListener("click", () => {
      failedKey = shownKey = null;
      update(state);
    });
    find(".curve-reset").addEventListener("click", () => zoomTo(null));
    find(".curve-peak").addEventListener("click", () => seek(active, peak));
    guide.addEventListener("pointerdown", startDrag);
    guide.addEventListener("pointermove", movePointer);
    guide.addEventListener("pointerup", endDrag);
    guide.addEventListener("pointercancel", () => { drag = hover = null; overlay(); });
    guide.addEventListener("pointerleave", () => { if (!drag) { hover = null; overlay(); } });
    guide.addEventListener("keydown", keydown);
    observer?.disconnect();
    observer = new ResizeObserver(draw);
    observer.observe(find(".curve-graph"));
    updateTools();
    message("选择已完成的算例后可查看结果曲线。");
  }

  function message(text, error = false) {
    const status = find(".curve-message");
    status.textContent = text;
    status.toggleAttribute("data-error", error);
  }

  function updateTools() {
    root.querySelectorAll("[data-profile]").forEach(button => {
      button.setAttribute("aria-pressed", button.dataset.profile === String(profile()));
    });
    controls.replaceChildren(...Object.entries(definitions)
      .filter(([key]) => key.startsWith("arc_") === profile())
      .map(([key]) => new Option(label(key), key)));
    controls.value = metric;
    find(".curve-active").textContent = `当前 ${state.segment?.name || state.span || ""}`;
    find(".curve-now").hidden = profile();
    const instructions = profile() ? "点击截面查看读数，弧长按未变形线缆计算。" : "点击定位回放，子帧对应本轮最近保存帧。";
    const notes = {
      mz: "每个保存帧取各单元起点、中点、终点的最大 |Mz|。",
      max_fx: "取单元中点 Fx 的最大值，正为拉伸。",
      min_fx: "取单元中点 Fx 的最小值，负为受压。",
      fixture_contact_sum_of_pair_force_N: "各接触对的力幅值之和，不代表合力。",
      fixture_friction_peak_N: "取每个采样时刻最大的单对切向接触力。",
      fixture_contact_peak_N: "取每个采样时刻最大的单对接触力，含摩擦分量。",
    };
    const gapNote = `负值表示采样干涉。${state.threshold > 0 ? `浅黄区为当前安全间隙 ${state.threshold} mm 以下的非负净空。` : ""}`;
    const timing = stepCurve() ? "横轴为每步开始的检测时刻。初态与第 1 步均在 0 秒，用方向键区分。" :
      sampledContact() ? "按源运动采样，帧号和时间标在步末。除初态外，接触检测早一个积分步。" : "";
    find(".curve-help").textContent = `${gapSurface() ? gapNote : notes[metric] || ""}${timing}${instructions} 横向框选放大，方向键移动，回车定位。`;
  }

  function setMetric(key, point = null) {
    if (!Object.hasOwn(definitions, key)) return;
    focusPoint = point;
    if (point) {
      hover = null;
      if (zoom && (point.jumpStep != null || point.time_s < zoom[0] || point.time_s > zoom[1])) zoomTo(null);
    }
    metric = key;
    if (profile()) arcKey = key;
    else timeKey = key;
    updateTools();
    update(state);
  }

  async function load(id, analysis, index, signal) {
    const suffix = new URLSearchParams({ span:state.span, metric, index:profile() ? index : 0 });
    const url = `/api/runs/${encodeURIComponent(id)}/curves?${suffix}`;
    let data = cache.get(url);
    if (!data) {
      const response = await fetch(url, { signal });
      data = await response.json();
      if (!response.ok) throw new Error(data.error || "曲线读取失败。");
      if (!data.x?.length || data.y?.length !== data.x.length) throw new Error("没有可绘制的曲线。");
      cache.set(url, data);
      if (cache.size > 16) cache.delete(cache.keys().next().value);
    }
    return { ...data, analysis, poseIndex: index };
  }

  function match(analysis, pose) {
    return analysis.frames.findIndex(frame => frame.cycle === pose.cycle && frame.frame === pose.frame);
  }

  function update(input) {
    if (!root) init();
    const before = state;
    state = { ...input, index: input.index ?? 0 };
    if (before.span !== state.span || before.id !== state.id) {
      const result = state.analysis?.[state.span];
      const diagnostics = [...(result?.diagnostics || []), ...(result?.step_curves || [])];
      definitions = { ...standard, ...Object.fromEntries(diagnostics.map(item => [item.key, [item.label, item.unit, "max"]])) };
      if (!result?.clearance) delete definitions.gap;
      if (!result?.fixture_clearance) delete definitions.fixture_gap;
      if (!Object.hasOwn(definitions, timeKey)) timeKey = "radius";
      if (!Object.hasOwn(definitions, metric)) metric = timeKey;
      focusPoint = null;
      updateTools();
    } else if (before.baseId !== state.baseId && selection?.series === active && active && !profile()) {
      focusPoint = sample(active, selection.row);
    }
    if (!state.id || !currentPose()) {
      loading?.abort();
      loading = active = baseline = scales = shownKey = requestedKey = failedKey = null;
      find(".curve-content").hidden = true;
      find(".curve-retry").hidden = true;
      find(".curve-reset").disabled = true;
      message("选择已完成的算例后可查看结果曲线。");
      return;
    }
    const base = state.baseAnalysis && state.baseId !== state.id ? state.baseId : null;
    const key = [state.id, base, state.span, metric].join(":");
    if ((key === requestedKey && loading) || failedKey === key) return;
    failedKey = null;
    if (key !== shownKey) {
      selection = hover = drag = active = baseline = zoom = scales = null;
      find(".curve-content").hidden = true;
      find(".curve-retry").hidden = true;
      find(".curve-reset").disabled = true;
      message("正在读取曲线…");
    } else if (active && (!profile() || active.poseIndex === state.index)) {
      if (before.index !== state.index) selection = null;
      overlay();
      jumpToStep();
      return;
    }
    loading?.abort();
    loading = new AbortController();
    requestedKey = key;
    const pose = currentPose();
    const baseIndex = base && profile() ? match(state.baseAnalysis, pose) : 0;
    const index = state.index;
    const request = loading;
    const pending = [load(state.id, state.analysis, index, request.signal)];
    if (base && baseIndex >= 0) pending.push(load(base, state.baseAnalysis, baseIndex, request.signal));
    Promise.allSettled(pending).then(([primary, reference]) => {
      if (request !== loading) return;
      loading = null;
      if (primary.status === "rejected") {
        failedKey = key;
        active = baseline = scales = null;
        find(".curve-content").hidden = true;
        find(".curve-retry").hidden = false;
        find(".curve-reset").disabled = true;
        message(primary.reason.message, true);
        return;
      }
      shownKey = key;
      active = primary.value;
      baseline = reference?.value;
      hover = drag = selection = null;
      find(".curve-content").hidden = false;
      find(".curve-retry").hidden = !reference?.reason;
      find(".curve-base").hidden = !baseline;
      message(reference?.reason ? `基准曲线不可用，${reference.reason.message}` :
        baseIndex < 0 ? "基准算例没有对应轮次与帧，仅展示当前曲线。" : "");
      draw();
      jumpToStep();
      if (profile() && index !== state.index) update(state);
    });
  }

  function sample(series, row) {
    const index = profile() ? series.poseIndex : (series.index?.[row] ?? row);
    const saved = series.analysis.frames[index];
    const isBase = series === baseline;
    const result = {
      ...saved, index, isBase, span: state.span, color: color(), surface:gapSurface(), value: series.y[row], unit: unit(),
      label: (isBase ? "基准 · " : "") + label(),
    };
    if (profile()) {
      return { ...result, arc_mm: series.x[row], element: Math.floor(row / 3) + 1, eta: row % 3 - 1 };
    }
    if (series.frame) {
      result.cycle = series.cycle[row];
      result.frame = series.frame[row];
      result.time_s = series.x[row];
    }
    if (series.timing === "step_start") result.step = row;
    return result;
  }

  function jumpToStep() {
    const row = focusPoint?.jumpStep;
    if (row == null) return;
    focusPoint = null;
    if (active.timing !== "step_start" || !Number.isInteger(row) || row < 0 || row >= active.y.length) {
      message("峰值步号与已保存的接触记录不匹配。", true);
      return;
    }
    seek(active, row);
    root.scrollIntoView({block:"nearest"});
  }

  function seek(series, row) {
    if (!series || row == null || (profile() && active.poseIndex !== state.index)) return;
    const point = sample(series, row);
    const saved = series.analysis.frames[point.index];
    const index = point.isBase ? match(state.analysis, saved) : point.index;
    if (index < 0 || (point.isBase && profile())) {
      message(index < 0 ? "当前算例没有基准中的这一轮次和帧，无法联动回放。" : "基准截面仅供读数，请点击当前算例的实线定位截面。");
      selection = { series, row };
      overlay();
      return;
    }
    if (baseline) message("");
    callbacks.onSeek?.(index, { ...point, index });
    if (active && (series === active || series === baseline)) {
      selection = { series, row };
      overlay();
    }
  }

  function lowerBound(values, target) {
    let low = 0, high = values.length;
    while (low < high) {
      const middle = Math.floor((low + high) / 2);
      if (values[middle] < target) low = middle + 1;
      else high = middle;
    }
    return low;
  }

  function nearest(series, horizontal, vertical) {
    const { x, y } = series;
    let row = Math.min(lowerBound(x, horizontal), x.length - 1);
    if (row && Math.abs(horizontal - x[row - 1]) < Math.abs(horizontal - x[row])) row--;
    if (vertical != null) {
      for (const other of [row - 1, row + 1]) {
        if (x[row] === x[other] && Math.abs(vertical - y[row]) > Math.abs(vertical - y[other])) row = other;
      }
    }
    return row;
  }

  function bounds(series, left, right) {
    const start = lowerBound(series.x, left);
    let stop = lowerBound(series.x, right);
    while (series.x[stop] === right) stop++;
    return [start, stop];
  }

  function zoomTo(range) {
    zoom = range;
    hover = drag = selection = null;
    find(".curve-reset").disabled = !range;
    draw();
  }

  function ticksBetween(start, end, count) {
    const interval = (end - start) / count;
    const magnitude = 10 ** Math.floor(Math.log10(interval));
    const step = magnitude * [1, 2, 2.5, 5, 10].find(size => size * magnitude >= interval);
    const first = Math.ceil(start / step) * step;
    const ticks = [];
    for (let index = 0; index <= count + 1; index++) {
      const value = first + step * index;
      if (value > end + step * 1e-8) break;
      ticks.push(Math.abs(value) < step * 1e-8 ? 0 : Number(value.toPrecision(10)));
    }
    return ticks;
  }

  function resize(canvas, width, height) {
    const ratio = Math.min(window.devicePixelRatio || 1, 3);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const context = canvas.getContext("2d");
    context.scale(ratio, ratio);
    return context;
  }

  function line(context, x1, y1, x2, y2, stroke, width = 1) {
    context.beginPath();
    context.moveTo(x1, y1);
    context.lineTo(x2, y2);
    context.lineWidth = width;
    context.strokeStyle = stroke;
    context.stroke();
  }

  function dot(context, x, y, fill, radius) {
    context.beginPath();
    context.arc(x, y, radius, 0, Math.PI * 2);
    context.fillStyle = fill;
    context.fill();
    context.lineWidth = 1.5;
    context.strokeStyle = "white";
    context.stroke();
  }

  function draw() {
    if (!active || !chart.clientWidth || !chart.clientHeight) return;
    const style = getComputedStyle(root);
    const css = name => style.getPropertyValue(`--curve-${name}`).trim();
    const width = chart.clientWidth, height = chart.clientHeight;
    const context = resize(chart, width, height);
    resize(guide, width, height);
    const left = width < 380 ? 52 : 65, right = width - 14, top = 23, bottom = height - 27;
    const series = [baseline, active].filter(Boolean);
    const fullRight = Math.max(...series.map(item => item.x.at(-1)));
    const fullLeft = Math.min(...series.map(item => item.x[0]));
    const [start, end] = zoom || [fullLeft, fullRight > fullLeft ? fullRight : fullLeft + 1];
    const mode = definitions[metric][2];
    const score = value => mode === "min" ? -value : mode === "abs" ? Math.abs(value) : value;
    let low = Infinity, high = -Infinity;
    peak = null;
    for (const item of series) {
      const [first, stop] = bounds(item, start, end);
      for (let row = first; row < stop; row++) {
        const value = item.y[row];
        low = Math.min(value, low);
        high = Math.max(value, high);
        if (item === active && (peak === null || score(value) > score(active.y[peak]))) peak = row;
      }
    }
    if (!Number.isFinite(low)) { zoomTo(null); return; }
    if (gapSurface()) { low = Math.min(low, 0); high = Math.max(high, state.threshold || 0); }
    const padding = (high - low) * 0.07 || Math.abs(high) * 0.04 || 1;
    high += padding;
    low -= padding;
    const x = value => left + (value - start) * (right - left) / (end - start);
    const y = value => bottom - (value - low) * (bottom - top) / (high - low);
    scales = { left, right, top, bottom, start, end, x, y, width, height,
      main: css("main"), base: css("base"), cursor: css("cursor"),
      horizontal: pixel => start + (end - start) * bound((pixel - left) / (right - left), 0, 1),
      vertical: pixel => low + (high - low) * (bottom - pixel) / (bottom - top),
    };
    context.font = '11px "Segoe UI", "Microsoft YaHei UI", sans-serif';
    context.fillStyle = style.getPropertyValue("--muted").trim() || "#52697a";
    context.fillText(`${label()} (${unit()})`, 3, 13, width - 96);
    context.textAlign = "right";
    context.fillText(profile() ? "参考弧长 (mm)" : stepCurve() ? "检测时刻 (s)" : "仿真时间 (s)", right, 13);
    for (const value of ticksBetween(low, high, 5)) {
      line(context, left, y(value), right, y(value), css("grid"));
      context.fillText(compact(value, 6), left - 7, y(value) + 4, left - 10);
    }
    const ticks = ticksBetween(start, end, bound(Math.floor((right - left) / 60), 2, 14));
    context.textAlign = "center";
    for (const value of ticks) {
      line(context, x(value), top, x(value), bottom, css("grid"));
      context.fillText(compact(value, 6), Math.min(x(value), width - 24), bottom + 17, 45);
    }
    if (low < 0 && high > 0) {
      if (gapSurface()) {
        context.fillStyle = "#fff2ef";
        context.fillRect(left, y(0), right - left, bottom - y(0));
        if (state.threshold > 0) {
          context.fillStyle = "#fff4d6";
          context.fillRect(left, y(state.threshold), right - left, y(0) - y(state.threshold));
          context.setLineDash([3,3]);
          line(context, left, y(state.threshold), right, y(state.threshold), "#a3660c");
          context.setLineDash([]);
        }
      }
      line(context, left, y(0), right, y(0), gapSurface() ? "#c5604b" : "#a9bdcc");
    }
    context.save();
    context.beginPath();
    context.rect(left, top, right - left, bottom - top);
    context.clip();
    for (const item of series) {
      const [first, stop] = bounds(item, start, end);
      const isBase = item === baseline;
      const stroke = isBase ? scales.base : scales.main;
      context.strokeStyle = stroke;
      context.lineWidth = isBase ? 1.5 : 1.7;
      context.lineJoin = "round";
      context.setLineDash(isBase ? [6, 4] : []);
      context.beginPath();
      const isolated = [];
      const startsAt = row => !row || row === item.x.length || (metric === "fixture_gap" && item.index[row] !== item.index[row-1] + 1);
      for (let row = Math.max(0, first - 1); row < Math.min(stop + 1, item.x.length); row++) {
        if (startsAt(row)) {
          context.moveTo(x(item.x[row]), y(item.y[row]));
          if (startsAt(row + 1)) isolated.push(row);
        } else context.lineTo(x(item.x[row]), y(item.y[row]));
      }
      context.stroke();
      context.setLineDash([]);
      for (const row of isolated) dot(context, x(item.x[row]), y(item.y[row]), stroke, 4);
    }
    context.restore();
    const indicator = find(".curve-peak");
    indicator.hidden = peak === null;
    if (peak !== null) {
      const point = sample(active, peak);
      const where = profile() ? `距 ${state.segment.from} ${compact(point.arc_mm, 2)} mm` : `第 ${point.cycle} 轮 F${compact(point.frame)}`;
      const kind = { min: "最小", max: "最大", abs: "绝对值峰值" }[mode];
      indicator.textContent = `${zoom ? "区间" : ""}${kind} ${compact(point.value)} ${unit()} · ${where}${stepCurve() ? " · " + stepName(point) : ""}`;
      dot(context, x(active.x[peak]), y(point.value), scales.main, 4.5);
    }
    guide.setAttribute("aria-label", `${state.segment?.name || state.span} ${label()}，${profile() ? "沿参考弧长" : "随时间"}变化，${peak === null ? "当前区间没有采样点" : indicator.textContent}`);
    overlay();
  }

  function overlay() {
    if (!active || !scales) return;
    const { width, height, x, y, top, bottom, start, end } = scales;
    const context = guide.getContext("2d");
    context.clearRect(0, 0, width, height);
    const current = currentPose().time_s;
    if (!profile() && focusPoint?.index === state.index) {
      selection = { series: active, row: focusPoint.step ?? nearest(active, focusPoint.time_s) };
      focusPoint = null;
    }
    if (!profile() && current >= start && current <= end) {
      line(context, x(current), top, x(current), bottom, scales.cursor, 1.5);
    }
    const focus = hover || selection || { series: active, row: profile() ? peak ?? 0 : nearest(active, current) };
    if (metric === "fixture_gap" && !hover && !selection && active.index[focus.row] !== state.index && !drag) {
      find(".curve-data span").textContent = `第 ${currentPose().cycle} 轮 F${currentPose().frame}`;
      find(".curve-data strong").textContent = "当前帧无有效夹具净空";
      find(".curve-base-value").hidden = true;
      return;
    }
    const sampleX = focus.series.x[focus.row];
    const point = sample(focus.series, focus.row);
    const inRange = sampleX >= start && sampleX <= end;
    if (inRange && (hover || selection || profile())) {
      context.setLineDash([3, 3]);
      line(context, x(sampleX), top, x(sampleX), bottom, "#688094");
      context.setLineDash([]);
    }
    const location = `第 ${point.cycle} 轮 F${compact(point.frame)}`;
    const detail = profile() ? `距 ${state.segment.from} ${compact(point.arc_mm, 2)} mm · 单元 ${point.element} η=${point.eta}`
      : `${stepCurve() ? stepName(point) + " · " : ""}${compact(point.time_s, 7)} s`;
    const saved = focus.series.analysis.frames[point.index];
    const replay = point.frame === saved.frame ? "" : ` → 回放 F${saved.frame}`;
    find(".curve-data span").textContent = `${point.isBase ? "基准 · " : ""}${location}${replay} · ${detail}`;
    for (const item of [active, baseline].filter(Boolean)) {
      const element = find(item === baseline ? ".curve-base-value" : ".curve-data strong");
      const prefix = item === baseline ? "基准" : "当前";
      if (sampleX < item.x[0] || sampleX > item.x.at(-1) + 1e-9) {
        element.textContent = `${prefix} —`;
        continue;
      }
      const row = item === focus.series || (stepCurve() && sampleX === 0) ? focus.row : nearest(item, sampleX);
      const offset = Math.abs(item.x[row] - sampleX) > 1e-8 ? ` @ ${compact(item.x[row])} ${profile() ? "mm" : "s"}` : "";
      element.textContent = `${prefix} ${compact(item.y[row])} ${unit()}${offset}`;
      if (item.x[row] >= start && item.x[row] <= end) {
        dot(context, x(item.x[row]), y(item.y[row]), item === baseline ? scales.base : scales.main, item === focus.series ? 5 : 3.5);
      }
    }
    find(".curve-base-value").hidden = !baseline;
    if (drag) {
      context.fillStyle = "rgba(31, 103, 169, .16)";
      context.fillRect(drag.start, top, drag.end - drag.start, bottom - top);
    }
  }

  function hit(event) {
    const horizontal = scales.horizontal(event.offsetX), vertical = scales.vertical(event.offsetY);
    if (peak !== null && Math.hypot(scales.x(active.x[peak]) - event.offsetX, scales.y(active.y[peak]) - event.offsetY) < 6) {
      return { series: active, row: peak };
    }
    let best;
    for (const series of [active, baseline].filter(Boolean)) {
      const closest = nearest(series, horizontal, vertical);
      const within = horizontal >= series.x[0] && horizontal <= series.x.at(-1) + 1e-9;
      const [first, stop] = bounds(series, scales.horizontal(event.offsetX - 2), scales.horizontal(event.offsetX + 2));
      for (let row = Math.min(first, closest); row <= Math.max(stop - 1, closest); row++) {
        const distance = Math.hypot(scales.x(series.x[row]) - event.offsetX, scales.y(series.y[row]) - event.offsetY);
        if (!best || (!best.within && within) || (within && distance < best.distance && (series === best.series || distance < 12))) {
          best = { series, row, distance, within };
        }
      }
    }
    return best;
  }

  function startDrag(event) {
    if (!scales || event.button !== 0 || !event.isPrimary) return;
    const pixel = bound(event.offsetX, scales.left, scales.right);
    guide.setPointerCapture(event.pointerId);
    drag = { start: pixel, end: pixel };
    movePointer(event);
  }

  function movePointer(event) {
    if (!scales || !event.isPrimary) return;
    if (drag) drag.end = bound(event.offsetX, scales.left, scales.right);
    hover = hit(event);
    overlay();
  }

  function endDrag(event) {
    if (!drag || !scales || !event.isPrimary) return;
    const start = drag.start, end = bound(event.offsetX, scales.left, scales.right);
    drag = null;
    if (Math.abs(start - end) > 6) {
      const range = [scales.horizontal(Math.min(start, end)), scales.horizontal(Math.max(start, end))];
      const [first, stop] = bounds(active, ...range);
      if (first < stop && active.x[first] !== active.x[stop - 1]) zoomTo(range);
      else overlay();
      return;
    }
    const { series, row } = hit(event);
    seek(series, row);
  }

  function keydown(event) {
    if (!active || !scales || !["ArrowLeft", "ArrowRight", "Home", "End", "Enter", "Escape"].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Escape") { zoomTo(null); return; }
    const [first, stop] = bounds(active, scales.start, scales.end);
    if (first >= stop) return;
    let row = selection?.series === active ? selection.row : profile() ? peak : nearest(active, currentPose().time_s);
    if (event.key === "ArrowLeft") row--;
    if (event.key === "ArrowRight") row++;
    if (event.key === "Home") row = first;
    if (event.key === "End") row = stop - 1;
    hover = null;
    selection = { series: active, row: bound(row, first, stop - 1) };
    if (event.key === "Enter") seek(active, selection.row);
    else overlay();
  }

  return { init, update, setMetric };
})();
