"use strict";

window.ChronoModels = (() => {
  const get = id => document.getElementById(id);
  const pickers = [get("model-picker"), get("draft-model-picker")];
  const dialog = get("model-dialog");
  const inspector = get("model-property");
  const materialKeys = { diameter_mm: "外径 mm", young_mpa: "弹性模量 MPa", density: "密度 kg/m³", poisson: "泊松比" };
  const constraints = { clamped: "夹紧", pinned: "铰接", sliding: "直线滑动", free: "自由端", guide: "固定导向" };
  const help = { clamped: "位置和方向随夹具运动。", pinned: "位置随夹具运动，三个转动方向自由。",
    sliding: "允许沿夹点局部切向轴滑动。", free: "端点可自由移动、转动。", guide: "固定段按导出走线随动。" };
  const palette = ["#ba501d", "#7043aa", "#1165ad", "#a52658", "#966514", "#17666d"];
  const all = model => model?.cables.flatMap(cable => cable.spans) || [];
  const flexible = model => all(model).filter(line => line.type === "flexible");
  const line = (model, id) => all(model).find(item => item.id === id);
  const owner = (model, id) => model.cables.find(cable => cable.spans.some(span => span.id === id));
  const namesByModel = new WeakMap();
  function labels(items, owners) {
    const names = new Map(items.map(item => [item.id, item.name]));
    function qualify(format) {
      const counts = new Map();
      for (const name of names.values()) counts.set(name, (counts.get(name) || 0) + 1);
      for (const [id, name] of names) if (counts.get(name) > 1) names.set(id, format(id, name));
    }
    if (owners) qualify((id, name) => `${owners.get(id)} · ${name}`);
    qualify((id, name) => `${name} · ${id}`);
    return names;
  }
  function displayNames(model) {
    if (!model) return;
    if (namesByModel.has(model)) return namesByModel.get(model);
    const cables = labels(model.cables);
    const spanOwners = new Map(), anchorOwners = new Map();
    for (const cable of model.cables) {
      const owner = cables.get(cable.id);
      for (const span of cable.spans) {
        spanOwners.set(span.id, owner);
        for (const id of [span.from, ...(span.guides || []), span.to]) anchorOwners.set(id, owner);
      }
    }
    const names = { cables, spans: labels(all(model), spanOwners), anchors: labels(model.anchors, anchorOwners) };
    namesByModel.set(model, names);
    return names;
  }
  const cableName = (model, id) => displayNames(model)?.cables.get(id) || id;
  const spanName = (model, id) => displayNames(model)?.spans.get(id) || id;
  const anchorName = (model, id) => displayNames(model)?.anchors.get(id) || id;
  const color = (model, id) => {
    const index = flexible(model).findIndex(item => item.id === id);
    return index < 0 ? "#137654" : palette[index % palette.length];
  };
  const signature = model => JSON.stringify([model?.id, model?.cables.map(cable => [cable.id,
    cable.spans.map(span => [span.id, span.type, span.from, span.to, span.guides || []])])]);
  const compatible = (left, right) => signature(left) === signature(right);
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const pathOf = value => String(value || "").replaceAll("/", "\\").replace(/\\+$/, "").toLowerCase();
  const inputs = new Map();
  const original = new WeakMap();
  const precise = input => original.get(input) ?? input.valueAsNumber;
  function displayValue(input, value) {
    const compact = Number.isFinite(value) ? Number(value.toPrecision(7)) : value;
    input.value = compact;
    original.delete(input);
    input.title = "";
    if (compact !== value) {
      original.set(input, value);
      input.title = `求解使用完整数值 ${value}`;
    }
    input.oninput = () => { original.delete(input); input.title = ""; };
  }
  const lengthKey = id => `length:${id}`;
  const materialKey = (id, key) => `material:${id}:${key}`;
  const path = () => field("input_dir").value.trim();
  const expectedDigest = () => info?.digest || "";
  const mismatch = () => pathOf(path()) !== pathOf(directory);
  const trialEnd = () => Math.min(model.motion.start_frame + 4, model.motion.end_frame);
  let model, directory = "", info, chosen, previewPath, pending = 0;
  let list = [], overrides = {}, bindings = {}, operation = "", busy = false;

  function setup() {
    get("model-mode").replaceChildren(...[...field("mode").options].map(item => item.cloneNode(true)));
    get("model-mode").onchange = event => {
      field("mode").value = event.target.value;
      form.dispatchEvent(new Event("input"));
    };
    get("model-viewer").addEventListener("objectchange", event => choose(event.detail.kind, event.detail.id, false));
    for (const picker of pickers) picker.onchange = () => {
      const item = list.find(item => item.id === picker.value);
      if (item) void switchTo(item.input_dir);
    };
    for (const control of document.querySelectorAll("[data-model-action]")) {
      control.onclick = () => openDialog(control.dataset.modelAction);
    }
    get("model-close").onclick = () => dialog.close();
    get("model-browse").onclick = async event => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const result = await request("/api/model/choose", {});
        if (result.path) get("model-import-path").value = result.path;
      } catch (error) { message("model-import-status", error.message, true); }
      finally { button.disabled = false; }
    };
    get("model-import").onsubmit = saveModel;
    get("model-restore").onclick = () => switchTo(directory, true);
  }

  async function refreshList() {
    const result = await request("/api/models");
    list = result.models;
    updatePickers();
  }

  function updatePickers() {
    const active = list.find(item => pathOf(item.input_dir) === pathOf(directory));
    const kinds = { saved: "本机", example: "示例" };
    const names = labels(list);
    for (const picker of pickers) {
      const options = list.map(item => new Option(`${kinds[item.kind] || "本机"} · ${names.get(item.id)}`, item.id));
      if (!active && model) {
        const kind = info?.archived ? "历史快照" : "目录";
        options.unshift(new Option(`${kind} · ${model.name}`, ""));
      }
      picker.replaceChildren(...options);
      picker.value = active?.id || "";
      picker.title = directory || model?.name || "";
      picker.disabled = busy || !model;
    }
  }

  function openDialog(action) {
    if (!model || busy) return;
    operation = action;
    const copy = action === "copy";
    get("model-dialog-title").textContent = { new: "新建模型", import: "导入模型", copy: "复制当前模型" }[action];
    get("model-import-name").value = copy ? `${model.name} 副本` : "";
    get("model-import-path").value = "";
    get("model-create-help").hidden = action !== "new";
    get("model-import-source").hidden = copy;
    get("model-import-submit").textContent = copy ? "保存副本并切换" : "导入并切换";
    get("model-import-hint").textContent = copy ? "复制当前模型和运动，保留待算的自由长度、材料、夹点约束和夹具设置。" :
      "将完整导出包复制到本机模型库，原始文件保持不变。";
    message("model-import-status", "");
    dialog.showModal();
    get("model-import-name").focus();
  }

  async function saveModel(event) {
    event.preventDefault();
    if (busy) return;
    const copy = operation === "copy";
    const name = get("model-import-name").value.trim();
    const input_dir = copy ? directory : get("model-import-path").value.trim();
    if (!name || (!copy && !input_dir)) {
      message("model-import-status", !name ? "请填写模型名称。" : "请选择导出目录。", true);
      get(!name ? "model-import-name" : "model-import-path").focus();
      return;
    }
    const payload = { input_dir, name };
    if (copy) {
      payload.source_id = list.find(item => pathOf(item.input_dir) === pathOf(directory))?.id;
      try { payload.params = values(true); }
      catch (error) { message("model-import-status", error.message, true); return; }
    }
    setBusy(true);
    message("model-import-status", "正在检查并复制模型包…");
    try {
      const result = await request("/api/models", payload);
      list.push(result);
      dialog.close();
      await switchTo(result.input_dir);
    } catch (error) { message("model-import-status", error.message, true); }
    finally { setBusy(false); }
  }

  function setBusy(value) {
    busy = value;
    for (const button of document.querySelectorAll("[data-model-action], #model-close, #model-import-submit, #model-restore")) button.disabled = value;
    for (const picker of pickers) picker.disabled = value || !model;
    updateStart();
    if (page === "batch") updateBatch();
  }

  async function loadRun(run, refinements) {
    if (!run?.params || busy) return;
    const revision = modelRevision;
    setBusy(true);
    message("action-message", "正在核对算例输入…");
    try {
      const checked = await request(`/api/runs/${encodeURIComponent(run.id)}/draft`);
      if (selected?.id !== run.id) return;
      message("action-message", "");
      if (modelRevision !== revision || page !== "single") return;
      const params = { ...run.params, ...run.requested, input_dir: checked.input_dir };
      if (refinements) params.refinements = refinements;
      let note = refinements ? `待算积分细分已从 ${run.params.refinements} 加密至 ${refinements}，原记录保留，尚未提交。` : "已核对输入并载入所选参数。";
      if (!refinements && run.requested && (run.requested.refinements !== run.params.refinements || run.requested.elements !== run.params.elements)) {
        note += ` 已恢复自动加密前的设置，${params.elements} 单元，积分细分 ${params.refinements}。`;
      }
      if (checked.archived) note += "原输入已移动或变更。已从历史快照载入，请保留该算例直至复算结束。";
      replaceDraft(params, note, run.model, checked, refinements ? "refinements" : null);
    } catch (error) {
      if (selected?.id === run.id) message("action-message", error.message, true);
    } finally { setBusy(false); }
  }

  async function switchTo(input_dir, restore = false) {
    const token = ++pending;
    setBusy(true);
    message("model-status", "正在读取模型运动与夹点…");
    message("form-note", "正在读取待算模型…");
    try {
      const result = await request("/api/model/check", { input_dir });
      if (pending !== token) return;
      const next = result.model;
      if (!next?.cables?.length) throw new Error("未取得模型清单，请重启求解界面。");
      const params = restore ? { ...settingsSnapshot(), lengths: {}, materials: {}, constraints: {}, fixture_bindings: {} } : {
        until: next.motion.end_frame, cycles: 1,
        contact: Boolean(next.parts?.length), clearance: config.blender_available,
      };
      params.input_dir = result.folder;
      replaceDraft(params, restore ? "已恢复导出模型的长度、材料、夹点约束和夹具设置。" : `已切换到 ${next.name}。`, next, result);
      message("model-status", "");
      return result;
    } catch (error) {
      if (pending === token) {
        message("model-status", error.message, true);
        message("form-note", error.message, true);
        updatePickers();
      }
    } finally { if (pending === token) setBusy(false); }
  }

  function numeric(label, name, value, key) {
    const input = element("input");
    input.type = "number";
    input.step = "any";
    input.min = "0";
    input.name = name;
    input.dataset.modelField = "";
    input.required = true;
    displayValue(input, value);
    input.setAttribute("aria-label", label);
    if (key === "poisson") input.dataset.poisson = "";
    else input.dataset.positive = "";
    return input;
  }

  function fill(source, params, checked) {
    model = source;
    directory = params.input_dir || "";
    info = checked;
    inputs.clear();
    overrides = Object.fromEntries(model.anchors.map(point => [point.id, params.constraints?.[point.id] || point.constraint]));
    bindings = Object.fromEntries(model.fixtures.map(item => {
      const source = Object.hasOwn(params.fixture_bindings || {}, item.name) ? params.fixture_bindings[item.name] : item;
      return [item.name, { anchor_id: source.anchor_id || null, exclusion_mm: source.anchor_id ? source.exclusion_mm : 0 }];
    }));
    const lengths = get("length-fields");
    lengths.replaceChildren();
    for (const span of flexible(model)) {
      const id = span.id;
      const name = lengthKey(id);
      const value = params.lengths?.[id] ?? span.length_mm;
      const label = element("label", null, "length-field");
      label.style.setProperty("--span", color(model, id));
      const caption = element("span", null, "span-name");
      const title = spanName(model, id);
      caption.append(element("b", title));
      caption.title = title.endsWith(` · ${id}`) ? title : `${title} · ${id}`;
      const wrapper = element("span", null, "input-with-unit big-input");
      const input = numeric(`${title} 自由长度 mm`, name, value);
      input.setAttribute("aria-describedby", "length-help");
      wrapper.append(input, element("span", "mm", "unit"));
      label.append(caption, wrapper);
      lengths.append(label);
      inputs.set(name, input);
    }
    const extra = get("additional-materials");
    extra.replaceChildren();
    model.cables.forEach((cable, index) => {
      const label = cableName(model, cable.id);
      const group = element("details", null, "disclosure");
      const grid = element("div", null, "field-grid");
      group.append(element("summary", `${label} · 材料`), grid);
      if (index) extra.append(group);
      else {
        get("material-caption").textContent = `${label} · 线缆材料`;
        get("material-help").textContent = `${label} 的外径、泊松比和密度。各线缆共用阻尼设置。`;
      }
      for (const [key, title] of Object.entries(materialKeys)) {
        const name = materialKey(cable.id, key);
        const value = params.materials?.[cable.id]?.[key] ?? cable[key];
        const input = index ? numeric(`${label} ${title}`, name, value, key) : field(key);
        if (!index) displayValue(input, value);
        if (index) {
          const label = element("label", null, "field");
          label.append(element("span", title), input);
          grid.append(label);
        }
        inputs.set(name, input);
      }
    });
    field("until").min = model.motion.start_frame;
    get("trial-run").title = `沿用当前模型与分析设置，试算首轮 F${model.motion.start_frame}–F${trialEnd()}。`;
    get("trial-run").textContent = `试算 ${trialEnd() - model.motion.start_frame + 1} 帧`;
    field("mode").value = params.mode || "independent";
    const coupled = flexible(model).length === 1 ? "联合求解" : "联合求解 · 线间接触";
    for (const picker of [field("mode"), get("model-mode")]) picker.querySelector('[value="coupled"]').textContent = coupled;
    updatePickers();
    buildTree();
    previewPath = null;
    choose("span", flexible(model)[0].id, false);
    if (!get("models-panel").hidden) preview();
  }

  function values(validate = false) {
    const read = key => {
      const input = inputs.get(key);
      if (validate) return readNumber(input);
      return Number.isFinite(precise(input)) ? precise(input) : "";
    };
    const lengths = Object.fromEntries(flexible(model).map(span => [span.id, read(lengthKey(span.id))]));
    const materials = Object.fromEntries(model.cables.map(cable => [cable.id, Object.fromEntries(
      Object.keys(materialKeys).map(key => [key, read(materialKey(cable.id, key))]))]));
    if (validate) {
      const invalid = model.fixtures.find(item => !Number.isFinite(bindings[item.name].exclusion_mm) || bindings[item.name].exclusion_mm < 0);
      if (invalid) throw new Error(`请在「模型与夹点」为夹具「${invalid.name}」填写非负的安装排除长度。`);
    }
    return { model_id: model.id, expected_digest: expectedDigest(), lengths, materials, constraints: { ...overrides },
      fixture_bindings: structuredClone(bindings) };
  }

  function buildTree() {
    const tree = get("model-tree");
    tree.replaceChildren();
    get("model-name").textContent = model.name;
    const motion = model.motion;
    get("model-motion").textContent = `F${motion.start_frame}–F${motion.end_frame} · 循环起点 F${motion.reference_frame}`;
    get("model-counts").textContent = `${model.cables.length} 根线缆 · ${all(model).length} 段 · ${model.anchors.length} 个夹点`;
    function object(kind, item, label) {
      const button = element("button");
      button.type = "button";
      button.dataset.object = kind;
      button.dataset.id = item.id;
      if (kind === "span") button.style.setProperty("--line-color", color(model, item.id));
      const name = displayNames(model)[`${kind}s`]?.get(item.id) || item.name;
      button.append(element("span", name), element("small", label));
      button.title = name;
      button.onclick = () => choose(kind, item.id, true);
      return button;
    }
    for (const cable of model.cables) {
      const group = element("section");
      group.append(object("cable", cable, `${cable.spans.length} 段`));
      for (const span of cable.spans) group.append(object("span", span, span.type === "fixed" ? "固定" : "活动"));
      tree.append(group);
    }
    const anchors = element("details");
    anchors.open = true;
    anchors.append(element("summary", `夹点 · ${model.anchors.length}`));
    for (const point of model.anchors) {
      const sliding = overrides[point.id] === "sliding" && all(model).some(item => item.guides?.includes(point.id));
      anchors.append(object("anchor", point, sliding ? "穿线导向" : constraints[overrides[point.id]]));
    }
    tree.append(anchors);
    for (const [kind, label, items] of [["part", "结构件", model.parts], ["fixture", "夹具", model.fixtures]]) {
      if (!items.length) continue;
      const group = element("details");
      group.append(element("summary", `${label} · ${items.length}`));
      for (const part of items) group.append(object(kind, { id:part.name, name:part.name }, kind === "fixture" ? fixtureLabel(part.name) : "结构"));
      tree.append(group);
    }
  }

  function linkedSpans(id) {
    return flexible(model).filter(span => span.from === id || span.to === id || span.guides.includes(id));
  }

  function fixtureLabel(name) {
    const binding = bindings[name];
    if (!binding.anchor_id) return "未关联";
    if (!Number.isFinite(binding.exclusion_mm) || binding.exclusion_mm < 0) return "请核对";
    if (overrides[binding.anchor_id] === "free" || !binding.exclusion_mm || !linkedSpans(binding.anchor_id).length) return "不排除";
    return `${binding.exclusion_mm} mm`;
  }

  function editFixture(name) {
    const binding = bindings[name];
    const select = element("select");
    select.replaceChildren(new Option("未关联", ""), ...model.anchors.map(point => new Option(anchorName(model, point.id), point.id)));
    select.value = binding.anchor_id || "";
    const owner = element("label", null, "field");
    owner.append(element("span", "所属夹点"), select);
    const input = element("input");
    input.type = "number";
    input.min = 0;
    input.step = "any";
    input.required = true;
    input.value = binding.exclusion_mm ?? "";
    const length = element("label", null, "field");
    length.append(element("span", "安装排除 mm"), input);
    const hint = element("p", null, "hint");
    const explain = () => {
      const id = binding.anchor_id;
      const linked = linkedSpans(id);
      input.disabled = !id;
      const invalid = !input.disabled && !input.validity.valid;
      input.setAttribute("aria-invalid", String(invalid));
      const detail = !id ? "未关联夹点，检查整个夹具。" : invalid ? "请填写非负长度。" :
        overrides[id] === "free" || !linked.length ? "自由端或仅连固定段的夹点不排除安装区。" :
        !binding.exclusion_mm ? "排除长度为 0，检查整个夹具。" :
        `${linked.map(span => spanName(model, span.id)).join("、")} 沿线${linked.some(span => span.guides.includes(id)) ? "两侧各" : ""}排除 ${binding.exclusion_mm} mm。`;
      hint.textContent = `${detail} 仅影响该夹具的净空与接触，随动关系由 Blender 定义。`;
      for (const button of get("model-tree").querySelectorAll('[data-object="fixture"]')) {
        if (button.dataset.id === name) button.querySelector("small").textContent = fixtureLabel(name);
      }
    };
    const changed = () => {
      binding.anchor_id = select.value || null;
      if (!binding.anchor_id) input.value = "0";
      binding.exclusion_mm = Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : null;
      explain();
      ChronoPreview.mounts(bindings, overrides);
      form.dispatchEvent(new Event("input"));
    };
    input.oninput = select.onchange = changed;
    explain();
    inspector.append(element("h3", name), owner, length, hint);
  }

  function linkedInput(key, title) {
    const source = inputs.get(key);
    const input = source.cloneNode();
    input.removeAttribute("name");
    input.removeAttribute("aria-describedby");
    input.setAttribute("aria-label", title);
    input.dataset.link = key;
    input.value = source.value;
    input.oninput = () => {
      source.value = input.value;
      source.dispatchEvent(new Event("input", { bubbles: true }));
      const value = input.valueAsNumber;
      const bad = !Number.isFinite(value) || (key.endsWith(":poisson") ? value < 0 || value >= 0.5 : value <= 0);
      input.setAttribute("aria-invalid", String(bad));
      if (key.endsWith(":diameter_mm") && !bad) ChronoPreview.diameters(values().materials);
    };
    const label = element("label", null, "field");
    label.append(element("span", title), input);
    return label;
  }

  function editAnchor(id) {
    const point = model.anchors.find(item => item.id === id);
    const linked = all(model).filter(span => [span.from, span.to, ...(span.guides || [])].includes(id));
    const guide = linked.some(span => span.guides?.includes(id));
    const fixed = linked.some(span => span.type === "fixed");
    const options = guide || fixed ? [point.constraint] : linked.length > 1 ? ["clamped", "pinned"] : ["clamped", "pinned", "sliding", "free"];
    const control = element("select");
    control.id = "anchor-constraint";
    control.replaceChildren(...options.map(key => new Option(guide && !fixed ? "无摩擦穿线导向" : constraints[key], key)));
    control.value = overrides[id];
    control.disabled = options.length === 1;
    const label = element("label", null, "field");
    label.append(element("span", "夹点约束"), control);
    const hint = element("p", null, "hint");
    const explain = () => {
      if (guide && !fixed) { hint.textContent = "连续梁沿导向点无摩擦穿线，导向定义来自模型。"; return; }
      hint.textContent = help[control.value] + (guide ? "中间导向由走线定义。" : fixed ? "固定段端点必须夹紧。" :
        linked.length > 1 ? "公共端点仅允许夹紧或铰接。" : "");
    };
    explain();
    control.onchange = () => {
      overrides[id] = control.value;
      explain();
      document.querySelector('#model-tree [aria-pressed="true"] small').textContent = constraints[control.value];
      for (const button of get("model-tree").querySelectorAll('[data-object="fixture"]')) {
        button.querySelector("small").textContent = fixtureLabel(button.dataset.id);
      }
      ChronoPreview.mounts(bindings, overrides);
      form.dispatchEvent(new Event("input"));
    };
    inspector.append(element("h3", anchorName(model, id)), element("p", `${id} · 顶点 ${point.vertex} · 切向轴 ${point.axis}`, "hint"), label, hint,
      element("h4", "关联线段"));
    for (const span of linked) {
      const button = element("button", spanName(model, span.id), "jump-link");
      button.onclick = () => choose("span", span.id, true);
      inspector.append(button);
    }
  }

  function choose(kind, id, focus) {
    chosen = { kind, id };
    for (const button of get("model-tree").querySelectorAll("button")) {
      const active = button.dataset.object === kind && button.dataset.id === id;
      button.setAttribute("aria-pressed", String(active));
      if (active && button.closest("details")) button.closest("details").open = true;
    }
    inspector.replaceChildren();
    if (kind === "anchor") editAnchor(id);
    else if (kind === "fixture") editFixture(id);
    else if (kind === "part") inspector.append(element("h3", id), element("p", "结构件随导出运动移动。在「仿真分析」中开启结构接触或净空检查。", "hint"));
    else {
      const span = kind === "span" && line(model, id);
      const cable = span ? owner(model, id) : model.cables.find(item => item.id === id);
      inspector.append(element("h3", span ? spanName(model, span.id) : cableName(model, cable.id)));
      if (span) {
        const endpoints = [span.from, ...(span.guides || []), span.to];
        const links = element("div", null, "model-links");
        for (const point of endpoints) {
          const button = element("button", anchorName(model, point), "jump-link");
          button.title = point;
          button.onclick = () => choose("anchor", point, true);
          if (links.childElementCount) links.append(" → ");
          links.append(button);
        }
        inspector.append(links);
        if (span.type === "fixed") inspector.append(element("p", "固定段随结构运动，走线由模型指定。", "hint"));
        else inspector.append(linkedInput(lengthKey(id), "自由长度 mm"));
      }
      const grid = element("div", null, "field-grid");
      for (const [key, title] of Object.entries(materialKeys)) grid.append(linkedInput(materialKey(cable.id, key), title));
      inspector.append(element("h4", `${cableName(model, cable.id)} · 材料`), grid, element("p", "材料应用到这根线缆的全部活动段。", "hint"));
    }
    if (focus || previewPath) ChronoPreview.selectObject(chosen, focus);
  }

  function sync() {
    const mode = field("mode").value;
    get("model-mode").value = mode;
    const note = mode !== "coupled" ? "各活动段分别求解，不计算线间接触力。" :
      flexible(model).length === 1 ? "当前仅有 1 个活动段，不产生线间接触。" : "在同一系统中计算各活动段及线间接触。";
    get("mode-hint").textContent = get("model-mode-note").textContent = note;
    for (const input of inspector.querySelectorAll("[data-link]")) {
      const source = inputs.get(input.dataset.link);
      if (document.activeElement !== input) input.value = source.value;
      input.title = source.title;
    }
  }

  function preview() {
    if (!model) return;
    const options = { input_dir: directory, expected_digest: expectedDigest() };
    const key = JSON.stringify(options);
    if (key !== previewPath) {
      previewPath = key;
      ChronoPreview.clear();
      void ChronoPreview.update({ id: key, preview: options, model });
    }
    ChronoPreview.mounts(bindings, overrides);
    ChronoPreview.selectObject(chosen, false);
    ChronoPreview.diameters(values().materials);
    ChronoPreview.resize();
  }

  function changes(left, right, before, after) {
    if (!before || !after) return [];
    if (!compatible(before, after)) return [`模型　${before.name} → ${after.name}`];
    const rows = [];
    const add = (title, first, second) => {
      if (first !== second) rows.push(`${title}　${first === "" ? "未填" : first} → ${second === "" ? "未填" : second}`);
    };
    const original = (params, span) => params.lengths?.[span.id] ?? span.length_mm;
    for (const span of flexible(after)) add(`${spanName(after, span.id)} mm`, original(left, line(before, span.id)), original(right, span));
    for (const [index, cable] of after.cables.entries()) {
      for (const [key, label] of Object.entries(materialKeys)) add(`${cableName(after, cable.id)} ${label}`,
        left.materials?.[cable.id]?.[key] ?? before.cables[index][key], right.materials?.[cable.id]?.[key] ?? cable[key]);
    }
    for (const point of after.anchors) add(anchorName(after, point.id), constraints[left.constraints?.[point.id] || before.anchors.find(item => item.id === point.id)?.constraint],
      constraints[right.constraints?.[point.id] || point.constraint]);
    const mount = (params, source, name) => {
      const item = Object.hasOwn(params.fixture_bindings || {}, name) ? params.fixture_bindings[name] : source.fixtures.find(part => part.name === name);
      if (!item) return "无此夹具";
      return item.anchor_id ? `${anchorName(source, item.anchor_id)} / ${item.exclusion_mm ?? "未填"} mm` : "未关联";
    };
    const fixtures = new Set([...before.fixtures, ...after.fixtures].map(item => item.name));
    for (const name of fixtures) add(name, mount(left, before, name), mount(right, after, name));
    return rows;
  }

  return { setup, refreshList, switchTo, loadRun, fill, values, sync, preview, changes, compatible, all, line, owner, color,
    flexible, cableName, spanName, anchorName, mismatch, trialEnd, materialKeys, precise, length: id => inputs.get(lengthKey(id)),
    get model() { return model; }, get info() { return info; }, get busy() { return busy; } };
})();
