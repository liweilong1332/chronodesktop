"use strict";

function createChronoViewer(root, editing = false) {
  if (!root) return;
  const $ = (selector) => root.querySelector(selector);
  const all = (selector) => [...root.querySelectorAll(selector)];
  let spans = [], labels = {}, colors = {}, selectedObject, materials;
  let bindings, constraints, focusedGap, sections = [];
  const layersId = editing ? "preview-layers" : "cv-layers";
  const columns = { fx: 0, mz: 5 };
  const key = (cycle, frame) => `${cycle}/${frame}`;
  const text = (node, value) => { if (node.textContent !== value) node.textContent = value; };
  const number = (value, digits = 4) => Number.isFinite(value) ? Number(value.toPrecision(digits)).toString() : "—";
  const buttons = (items, attr) => Object.entries(items).map(([id, name]) =>
    `<button type="button" data-${attr}="${id}" aria-pressed="false">${name}</button>`).join("");
  root.innerHTML = `
    <div class="cv-tools">
      <div class="cv-group cv-views" aria-label="视角" role="group"></div>
      <div class="cv-group" aria-label="着色" role="group" ${editing ? "hidden" : ""}>${buttons({span:"分段",fx:"轴力",mz:"弯矩"}, "color")}</div>
      <button type="button" data-action="layers" aria-expanded="false" aria-controls="${layersId}">
        <svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="m2 6 8-4 8 4-8 4zM2 10l8 4 8-4M2 14l8 4 8-4"/></svg>图层
      </button>
    </div>
    <div class="cv-stage">
      <div class="cv-viewport" role="img" aria-label="Chrono 线缆及结构三维回放"></div>
      <svg class="cv-mounts" aria-hidden="true"></svg>
      <div class="cv-axes" aria-hidden="true"><svg width="66" height="66" viewBox="-33 -33 66 66">
        ${["X","Y","Z"].map((axis) => `<g class="cv-axis-${axis}"><line stroke="currentColor" stroke-width="1.6"/><text dominant-baseline="central" text-anchor="middle" fill="currentColor">${axis}</text></g>`).join("")}
      </svg></div>
      <span class="cv-frame"></span>
      <div class="cv-markers"></div><div class="cv-gaps"></div>
      <div class="cv-overlay-status" role="status" hidden></div>
      <div id="${layersId}" class="cv-layers" hidden>
        <label class="cv-style">结构<select aria-label="结构显示方式"><option value="solid">实体</option><option value="alpha" selected>半透明</option><option value="off">仅线缆</option></select></label>
        <label><input type="checkbox" data-check="points" ${editing ? "checked" : ""}>显示夹点</label>
        <label><input type="checkbox" data-check="gaps" checked>结构净空标记</label>
        <label><input type="checkbox" data-check="fixture-gaps" checked>夹具净空标记</label>
        <label><input type="checkbox" data-check="mounts">安装排除区</label>
        <label><input type="checkbox" data-check="initial">叠加初始线形</label>
        <label><input type="checkbox" data-check="base">叠加基准线形 · 同轮同帧</label>
        <button type="button" data-action="show-all">显示全部结构</button>
        <div class="cv-parts"></div>
      </div>
      <div class="cv-message" role="status" hidden><span></span><button type="button" data-action="retry">重新加载</button></div>
    </div>
    <aside class="cv-inspect" hidden>
      <button type="button" aria-label="关闭截面数据" data-action="dismiss">×</button>
      <strong></strong><div></div>
    </aside>
    <div class="cv-bottom">
      <div class="cv-legend"></div>
      <span class="cv-tip">拖动旋转 · 右键平移 · 滚轮缩放 · 双击聚焦${editing ? "" : " · 点线缆查截面"}</span>
    </div>`;
  const viewport = $(".cv-viewport");
  const layers = $(".cv-layers");
  const partList = $(".cv-parts");
  const mode = $(".cv-style select");
  const baseCheck = $('[data-check="base"]');
  const initialCheck = $('[data-check="initial"]');
  const gapCheck = $('[data-check="gaps"]');
  const fixtureCheck = $('[data-check="fixture-gaps"]');
  const mountCheck = $('[data-check="mounts"]');
  const mountLayer = $(".cv-mounts");
  const surfaces = {
    structure: { label:"结构", kind:"part", key:"clearance", check:gapCheck },
    fixture: { label:"夹具", kind:"fixture", key:"fixture_clearance", check:fixtureCheck },
  };
  const inspection = $(".cv-inspect");
  const overlayStatus = $(".cv-overlay-status");
  const legend = $(".cv-legend");
  const message = $(".cv-message");
  const pointCheck = $('[data-check="points"]');
  if (editing) for (const control of [gapCheck, fixtureCheck, baseCheck, initialCheck]) control.closest("label").hidden = true;
  const markers = new Map();
  const anchors = new Map();
  const movingEnds = new Map();
  const sampleMarker = document.createElement("span");
  sampleMarker.className = "cv-pin";
  sampleMarker.dataset.pin = "sample";
  sampleMarker.hidden = true;
  const axes = all(".cv-axes g");
  let gapButtons = [], optionButtons = [];
  let selectedSample = null;
  let THREE, renderer, scene, camera, controls, raycaster, initPromise;
  let current, baseline, mainRequest, baseRequest, pendingFocus, desired = {};
  let color = "span", view = "overview", target, row = -1, drawHandle, manualCamera = false;
  let baseMessage = "", clearanceWarning = "", scale = 0;

  function decode(buffer) {
    const headerLength = new DataView(buffer).getUint32(0, true);
    const metadata = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, headerLength)));
    if (metadata.version !== 1) throw new Error("三维数据版本不匹配，请重启求解界面并刷新页面。");
    const read = ([offset, length], type = Float32Array) => new type(buffer, 4 + headerLength + 4 * offset, length);
    for (const [id, data] of Object.entries(metadata.anchors || {})) metadata.anchors[id] = read(data);
    for (const span of Object.values(metadata.spans)) {
      for (const property of ["points", "wrenches", "arc"]) if (span[property]) span[property] = read(span[property]);
    }
    for (const part of metadata.parts) {
      part.vertices = read(part.vertices);
      part.faces = read(part.faces, Uint32Array);
      part.poses = read(part.poses);
    }
    metadata.rows = new Map(metadata.timeline.map(([cycle,frame], index) => [key(cycle,frame), index]));
    return metadata;
  }

  async function getData(id, signal, preview) {
    const response = preview ? await fetch("/api/model/preview", { signal, method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(preview) }) :
      await fetch(`/api/runs/${encodeURIComponent(id)}/viewer`, { signal, cache:"no-store" });
    if (!response.ok) {
      const failure = await response.json().catch(() => ({}));
      throw new Error(failure.error || `三维数据请求失败（HTTP ${response.status}）。`);
    }
    const data = decode(await response.arrayBuffer());
    data.id = id;
    return data;
  }

  function showMessage(value, retry=false) {
    text(message.querySelector("span"),value);
    message.querySelector("button").hidden = !retry;
    message.hidden = !value;
  }

  function announce(span) {
    if (!spans.includes(span)) return;
    if (editing) root.dispatchEvent(new CustomEvent("objectchange", { detail: { kind: "span", id: span } }));
    else if (ChronoModels.line(current.model, span)?.type === "flexible") root.dispatchEvent(new CustomEvent("spanchange", { detail:{span} }));
  }

  function configure(data) {
    const model = data.model;
    spans = ChronoModels.all(model).map(item => item.id).filter(id => Object.hasOwn(data.spans, id));
    colors = Object.fromEntries(spans.map(id => [id, ChronoModels.color(model, id)]));
    labels = Object.fromEntries(spans.map(id => [id, ChronoModels.spanName(model, id)]));
    const cameras = $(".cv-views");
    cameras.replaceChildren();
    const views = ChronoModels.flexible(model).map(item => item.id);
    for (const id of ["overview", ...views]) {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.camera = id;
      button.textContent = id === "overview" ? "全景" : labels[id];
      if (id !== "overview") button.title = `${labels[id]} · ${id}`;
      cameras.append(button);
    }
    optionButtons = all("[data-color], [data-camera]");
    const layer = $(".cv-markers");
    layer.replaceChildren(sampleMarker);
    anchors.clear();
    movingEnds.clear();
    markers.clear();
    gapButtons = [];
    $(".cv-gaps").replaceChildren();
    mountCheck.disabled = !model.fixtures.length;
    for (const id of views) for (const surface of Object.keys(surfaces)) {
      const marker = document.createElement("span");
      marker.className = "cv-pin";
      marker.dataset.pin = id;
      marker.dataset.surface = surface;
      marker.hidden = true;
      marker.measure = document.createElement("span");
      marker.measure.className = "cv-measure";
      marker.append(marker.measure);
      markers.set(`${surface}/${id}`, marker);
      layer.append(marker);
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.gap = id;
      button.dataset.surface = surface;
      button.hidden = true;
      button.innerHTML = '<span class="cv-reading"></span><span class="cv-part"></span><small></small>';
      $(".cv-gaps").append(button);
      gapButtons.push(button);
    }
    const prefix = model.cables.length === 1 ? `${model.cables[0].name} · ` : "";
    const names = new Set(model.anchors.map(item => item.name));
    if (!editing) {
      const released = new Set(model.anchors.filter(item => ["free", "sliding"].includes(item.constraint)).map(item => item.id));
      for (const segment of ChronoModels.flexible(model)) {
        const span = data.spans[segment.id];
        if (released.has(segment.from)) movingEnds.set(segment.from, {span, index:0});
        if (released.has(segment.to)) movingEnds.set(segment.to, {span, index:span.count - 1});
      }
    }
    for (const anchor of model.anchors) {
      if (!data.anchors?.[anchor.id]) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cv-anchor";
      button.dataset.anchor = anchor.id;
      const name = ChronoModels.anchorName(model, anchor.id);
      const compact = prefix && name.startsWith(prefix) && name.slice(prefix.length);
      button.textContent = compact && !names.has(compact) ? compact : name;
      button.setAttribute("aria-label", name);
      button.title = `${button.getAttribute("aria-label")} · ${anchor.id}`;
      button.leader = document.createElement("span");
      button.leader.className = "cv-leader";
      button.leader.title = button.title;
      button.leader.hidden = true;
      layer.prepend(button.leader);
      button.hidden = true;
      button.onclick = () => {
        if (editing) root.dispatchEvent(new CustomEvent("objectchange", { detail: { kind: "anchor", id: anchor.id } }));
        else {
          selectedObject = { kind: "anchor", id: anchor.id };
          selectedSample = null;
          inspect(); requestDraw();
        }
      };
      button.leader.onclick = button.onclick;
      anchors.set(anchor.id, button);
      layer.append(button);
    }
    pointCheck.disabled = !anchors.size;
  }

  function setup() {
    if (initPromise) return initPromise;
    initPromise = Promise.all([import("/vendor/three.module.min.js"),import("/vendor/OrbitControls.js")])
      .then(([library, { OrbitControls }]) => {
        THREE = library;
        try {
          renderer = new THREE.WebGLRenderer({ alpha:true, antialias:true, powerPreference:"high-performance" });
        } catch {
          throw new Error("浏览器无法启用 WebGL。可启用硬件加速后重试，或使用 Chrono 原生回放。");
        }
        const canvas = renderer.domElement;
        viewport.replaceChildren(canvas);
        scene = new THREE.Scene();
        camera = new THREE.PerspectiveCamera(36, 1, 0.001, 500);
        camera.up.set(0,0,1);
        camera.position.set(1,-2,1);
        controls = new OrbitControls(camera, canvas);
        controls.minDistance = 0.015;
        controls.maxDistance = 100;
        controls.zoomToCursor = true;
        controls.addEventListener("change", requestDraw);
        controls.addEventListener("start", () => { manualCamera = true; });
        scene.add(new THREE.HemisphereLight(0xffffff, 0xc0d5e7, 1.9));
        const light = new THREE.DirectionalLight(0xfff9ef, 2.1);
        light.position.set(-2, -2, 4);
        scene.add(light);
        const rim = new THREE.DirectionalLight(0xddefff, 0.9);
        rim.position.set(2, 3, 1);
        scene.add(rim);
        raycaster = new THREE.Raycaster();
        let down;
        canvas.addEventListener("pointerdown", event => {
          setLayers(false);
          down = event.isPrimary && event.button === 0 ? [event.clientX,event.clientY] : null;
        });
        canvas.addEventListener("pointerup", event => {
          if (down && Math.hypot(event.clientX-down[0], event.clientY-down[1]) < 4) pick(event,false);
          down = null;
        });
        canvas.addEventListener("pointercancel", () => { down=null; });
        canvas.addEventListener("dblclick", event => pick(event,true));
        canvas.addEventListener("webglcontextlost", event => {
          event.preventDefault();
          showMessage("三维图形上下文已中断，正在等待浏览器恢复。",true);
        });
        canvas.addEventListener("webglcontextrestored", () => { showMessage(""); requestDraw(); });
        resize();
      }).catch(error => { initPromise = null; throw error; });
    return initPromise;
  }

  function dispose(objects) {
    for (const object of objects) {
      scene.remove(object);
      object.geometry.dispose();
      object.material.dispose();
    }
  }

  function release(data) {
    if (!data) return;
    dispose(data.parts.map(part => part.mesh).filter(Boolean));
    for (const span of Object.values(data.spans)) dispose([span.tube, span.ghost].filter(Boolean));
  }

  function makeParts(data) {
    const items = document.createDocumentFragment();
    const palette = [0x94a6b8,0x8c9ba8,0x71869c,0xabbbc9,0xc3d2dd];
    data.parts.forEach((part,index) => {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position",new THREE.BufferAttribute(part.vertices,3));
      geometry.setIndex(new THREE.BufferAttribute(part.faces,1));
      geometry.computeBoundingBox();
      const material = new THREE.MeshPhongMaterial({
        color: part.kind === "part" ? palette[index % palette.length] : 0x475f75,
        specular: 0x152638, shininess:22, flatShading:true, side:THREE.DoubleSide,
      });
      part.mesh = new THREE.Mesh(geometry,material);
      part.mesh.matrixAutoUpdate = false;
      part.mesh.name = part.name;
      scene.add(part.mesh);
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = true;
      checkbox.addEventListener("change", applyLayers);
      part.check = checkbox;
      label.append(checkbox,part.name);
      items.append(label);
    });
    partList.replaceChildren(items);
    applyLayers();
  }

  function applyLayers() {
    if (!current) return;
    const transparent = mode.value === "alpha";
    for (const part of current.parts) {
      part.mesh.visible = mode.value !== "off" && part.check.checked;
      const material = part.mesh.material;
      material.transparent = transparent;
      material.depthWrite = !transparent;
      material.needsUpdate = true;
    }
    if (row >= 0) updateMarkers();
    requestDraw();
  }

  function revealPart(kind, name) {
    const part = current.parts.find(item => item.kind === kind && item.name === name);
    if (!part || part.mesh.visible) return;
    part.check.checked = true;
    if (mode.value === "off") mode.value = "alpha";
    applyLayers();
  }

  const sides = 10;
  const circle = Array.from({length:sides},(_,index) => {
    const angle = index * 2 * Math.PI / sides;
    return [Math.cos(angle),Math.sin(angle)];
  });
  function makeCable(span, name, ghost) {
    const geometry = new THREE.BufferGeometry();
    const material = ghost ? new THREE.LineDashedMaterial({color:ghost,dashSize:0.009,gapSize:0.004,depthTest:false})
      : new THREE.MeshPhongMaterial({vertexColors:true,side:THREE.DoubleSide,shininess:18,specular:0x252b33});
    const line = ghost ? new THREE.Line(geometry,material) : new THREE.Mesh(geometry,material);
    const rings = span.wrenches ? span.count + span.elements - 1 : span.count;
    const size = ghost ? span.count : rings * sides;
    for (const key of ghost ? ["position"] : ["position","normal","color"]) {
      const attribute = new THREE.BufferAttribute(new Float32Array(3 * size), 3);
      geometry.setAttribute(key,attribute.setUsage(THREE.DynamicDrawUsage));
    }
    if (!ghost) {
      const faces = [];
      const divisions = (span.count-1) / (span.elements || 1);
      for (let ring = 0; ring < rings-1; ring++) {
        if ((ring+1)%(divisions+1)===0) continue;
        for (let side = 0; side < sides; side++) {
          const start = ring*sides+side;
          const next = ring*sides+(side+1)%sides;
          faces.push(start,next,next+sides, start,next+sides,start+sides);
        }
      }
      geometry.setIndex(faces);
    } else {
      geometry.setAttribute("lineDistance",new THREE.BufferAttribute(new Float32Array(size),1));
      line.renderOrder = 5;
      line.visible = false;
    }
    line.name = name;
    line.frustumCulled = false;
    scene.add(line);
    return line;
  }

  function setGhost(span,index,visible) {
    const line = span.ghost;
    if (!line) return;
    line.visible = visible;
    if (!visible || line.userData.index === index) return;
    line.userData.index = index;
    const {position,lineDistance} = line.geometry.attributes;
    const offset = index * span.count * 3;
    position.array.set(span.points.subarray(offset,offset+span.count*3));
    const previous = new THREE.Vector3();
    const point = new THREE.Vector3();
    for (let node=0;node<span.count;node++) {
      point.fromBufferAttribute(position,node);
      if (node) lineDistance.array[node] = lineDistance.array[node-1]+previous.distanceTo(point);
      previous.copy(point);
    }
    position.needsUpdate = lineDistance.needsUpdate = true;
  }

  function getPoint(span,index,at,out) {
    const base = Math.floor(at);
    const fraction = at-base;
    const offset = 3*(index*span.count+base);
    const values = span.points;
    if (!fraction) return out.fromArray(values, offset);
    return out.set(...[0,1,2].map(axis => values[offset+axis]*(1-fraction)+values[offset+axis+3]*fraction));
  }

  function mounts(nextBindings, nextConstraints) {
    bindings = nextBindings;
    constraints = nextConstraints;
    if (current && row >= 0) render();
  }

  function updateMounts() {
    sections = [];
    if (mountCheck.checked && !mountCheck.disabled) {
      const model = current.model;
      for (const fixture of model.fixtures) {
        if (selectedObject?.kind === "fixture" && selectedObject.id !== fixture.name) continue;
        const binding = bindings?.[fixture.name] || fixture;
        const owner = binding.anchor_id, width = binding.exclusion_mm / 1000;
        const constraint = constraints?.[owner] || model.anchors.find(item => item.id === owner)?.constraint;
        if (!owner || !(width > 0) || constraint === "free") continue;
        for (const segment of ChronoModels.flexible(model)) {
          if (![segment.from, segment.to, ...segment.guides].includes(owner)) continue;
          const line = current.spans[segment.id];
          const points = Array.from({length:line.count}, (_, at) => getPoint(line, row, at, new THREE.Vector3()));
          const arc = [0];
          const anchor = new THREE.Vector3().fromArray(current.anchors[owner], row * 3);
          const edge = new THREE.Line3(), projected = new THREE.Vector3();
          let center = 0, nearest = Infinity;
          for (let at = 1; at < points.length; at++) {
            edge.set(points[at-1], points[at]);
            const length = edge.distance();
            arc.push(arc[at-1] + length);
            if (constraint !== "sliding" || !length) continue;
            const fraction = edge.closestPointToPointParameter(anchor, true);
            const distance = edge.at(fraction, projected).distanceToSquared(anchor);
            if (distance < nearest) {
              nearest = distance;
              center = arc[at-1] + fraction * length;
            }
          }
          if (constraint !== "sliding" && owner === segment.to) center = arc.at(-1);
          const left = Math.max(0, center - width), right = Math.min(arc.at(-1), center + width);
          const clipped = [];
          for (let at = 1; at < points.length; at++) {
            const length = arc[at] - arc[at-1];
            if (arc[at] <= left || arc[at-1] >= right || !length) continue;
            edge.set(points[at-1], points[at]);
            if (!clipped.length) clipped.push(edge.at(Math.max(0, (left - arc[at-1]) / length), new THREE.Vector3()));
            clipped.push(edge.at(Math.min(1, (right - arc[at-1]) / length), new THREE.Vector3()));
          }
          if (clipped.length) sections.push({points:clipped, name:fixture.name, full:left === 0 && right === arc.at(-1)});
        }
      }
    }
    while (mountLayer.childElementCount > sections.length) mountLayer.lastChild.remove();
    while (mountLayer.childElementCount < sections.length) mountLayer.append(document.createElementNS("http://www.w3.org/2000/svg", "path"));
    mountLayer.style.display = sections.length ? "" : "none";
  }

  function drawMounts() {
    const width = viewport.clientWidth, height = viewport.clientHeight;
    const projected = new THREE.Vector3();
    sections.forEach(({points, name}, index) => {
      const path = mountLayer.children[index];
      path.dataset.fixture = name;
      let visible = false, shape = "";
      for (const point of points) {
        projected.copy(point).project(camera);
        if (Math.abs(projected.z) > 1) { visible = false; continue; }
        shape += `${visible ? "L" : "M"}${(1 + projected.x)*width/2} ${(1 - projected.y)*height/2}`;
        visible = true;
      }
      path.setAttribute("d", shape);
    });
  }

  function sampleField(span,element,sample) {
    const start = sample < 1 ? 0 : 1;
    const index = ((row * span.elements + element)*3 + start)*6 + columns[color];
    const value = span.wrenches[index];
    return value + (sample-start)*(span.wrenches[index+6]-value);
  }

  function updateCable(span,name) {
    const highlighted = selectedObject?.kind === "span" ? selectedObject.id === name :
      selectedObject?.kind === "cable" && ChronoModels.owner(current.model, name)?.id === selectedObject.id;
    span.tube.material.emissive.set(highlighted ? 0x302400 : 0x000000);
    const geometry = span.tube.geometry;
    const { position, normal, color:rgb } = geometry.attributes;
    const center = new THREE.Vector3(), tangent = new THREE.Vector3(), previous = new THREE.Vector3();
    const first = new THREE.Vector3(), second = new THREE.Vector3(), radial = new THREE.Vector3();
    const shade = new THREE.Color(color === "span" ? colors[name] : 0x586876);
    const low = new THREE.Color(0x195bb5), mid = new THREE.Color(0xeeeecf), high = new THREE.Color(0xd53e1b);
    const divisions = (span.count-1)/(span.elements || 1);
    const rings = position.count/sides;
    span.box.makeEmpty();
    for (let ring=0;ring<rings;ring++) {
      const element = Math.floor(ring/(divisions+1));
      const station = ring-element;
      getPoint(span,row,station,center);
      span.box.expandByPoint(center);
      getPoint(span,row,Math.max(station-1,0),previous);
      getPoint(span,row,Math.min(station+1,span.count-1),tangent).sub(previous).normalize();
      if (!ring || Math.abs(first.dot(tangent)) > 0.9999) {
        if (Math.abs(tangent.z)<0.95) first.set(0,0,1); else first.set(0,1,0);
      }
      second.crossVectors(tangent,first).normalize();
      first.crossVectors(second,tangent).normalize();
      if (color !== "span" && span.wrenches) {
        const value = sampleField(span,element,2*(station/divisions-element));
        shade.lerpColors(mid,value<0 ? low : high, Math.min(1,Math.abs(value)/scale));
      }
      for (let side=0;side<sides;side++) {
        const [cosine,sine] = circle[side];
        radial.copy(first).multiplyScalar(cosine).addScaledVector(second,sine);
        const index = ring*sides+side;
        normal.setXYZ(index,radial.x,radial.y,radial.z);
        radial.multiplyScalar(span.radius).add(center);
        position.setXYZ(index,radial.x,radial.y,radial.z);
        rgb.setXYZ(index,shade.r,shade.g,shade.b);
      }
    }
    position.needsUpdate = normal.needsUpdate = rgb.needsUpdate = true;
    geometry.computeBoundingSphere();
    setGhost(span,0,initialCheck.checked);
  }

  function targetBox() {
    const box = new THREE.Box3();
    const marker = markers.get(`${focusedGap}/${view}`);
    if (marker?.position) {
      box.expandByPoint(marker.position);
      if (marker.surfacePoint) box.expandByPoint(marker.surfacePoint);
      return box.expandByScalar(Math.max(0.0175, 7 * current.spans[view].radius));
    }
    const selected = editing && current.parts.find(part => part.kind === selectedObject?.kind && part.name === selectedObject.id);
    if (selected) {
      box.copy(selected.mesh.geometry.boundingBox).applyMatrix4(selected.mesh.matrix);
      if (selected.kind === "fixture") for (const section of sections) for (const point of section.points) box.expandByPoint(point);
      return box.expandByScalar(.006);
    }
    for (const name of view === "overview" ? spans : [view]) {
      box.union(current.spans[name].box);
      for (const ghost of [current.spans[name].ghost, baseline?.spans[name]?.ghost]) {
        if (ghost?.visible) {
          ghost.geometry.computeBoundingBox();
          box.union(ghost.geometry.boundingBox);
        }
      }
    }
    if (view === "overview") for (const part of current.parts) {
      if (part.mesh.visible) box.union(part.mesh.geometry.boundingBox.clone().applyMatrix4(part.mesh.matrix));
    }
    return box;
  }

  function fit() {
    if (!current || row < 0) return;
    manualCamera = false;
    const box = targetBox();
    target = box.getCenter(new THREE.Vector3());
    const direction = new THREE.Vector3(0.72, -1.65, 0.76).normalize();
    controls.target.copy(target);
    camera.position.copy(target).add(direction);
    camera.lookAt(target);
    const orientation = camera.quaternion.clone().invert();
    const tangent = Math.tan(camera.fov * Math.PI / 360);
    let distance = 0.07;
    for (const sideX of [box.min.x,box.max.x]) for (const sideY of [box.min.y,box.max.y]) {
      for (const sideZ of [box.min.z,box.max.z]) {
        const point = new THREE.Vector3(sideX,sideY,sideZ).sub(target).applyQuaternion(orientation);
        distance = Math.max(distance,point.z + Math.max(Math.abs(point.x)/camera.aspect,Math.abs(point.y))/tangent);
      }
    }
    camera.position.copy(target).addScaledVector(direction,distance*1.13);
    controls.update();
    requestDraw();
  }

  function moveTarget() {
    if (!target || !manualCamera) return fit();
    const next = targetBox().getCenter(new THREE.Vector3());
    const shift = next.clone().sub(target);
    controls.target.add(shift);
    camera.position.add(shift);
    target = next;
    controls.update();
  }

  function updateLegend() {
    const entries = [];
    const escapeName = name => name.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    if (color === "span") {
      entries.push(...spans.map(name => `<span class="cv-key" style="color:${colors[name]}">${escapeName(labels[name])}</span>`));
    } else {
      const unit = color === "fx" ? "N" : scale<0.1 ? "mN·m" : "N·m";
      const limit = number(scale*(unit === "mN·m" ? 1000 : 1),3);
      if (current.peaks[color] || desired[`${color}Limit`]) {
        entries.push(`<span>−${limit}</span><span class="cv-ramp">0</span><span>+${limit} ${unit}</span>`);
      }
      if (current.peaks[color] > scale) entries.push("<span class=\"cv-warn\">峰值超色标</span>");
      if (!current.peaks[color]) entries.push("<span>各截面为 0</span>");
      const missing = spans.filter(name => !current.spans[name].wrenches).map(name => labels[name]);
      if (missing.length) entries.push(`<span>${escapeName(missing.join("、"))} 无截面数据</span>`);
    }
    if (initialCheck.checked) entries.push('<span class="cv-key cv-first">初始</span>');
    if (baseCheck.checked && baseline) entries.push('<span class="cv-key cv-base">基准</span>');
    if (sections.length) {
      entries.push('<span class="cv-key cv-exclusion">安装排除区</span>');
      if (sections.some(section => section.full)) entries.push('<span class="cv-warn">排除范围覆盖整段，请核对长度</span>');
    }
    if (gapButtons.some(button => !button.hidden)) {
      entries.push('<span>○ 结构 · □ 夹具 · ◇ 网格表面</span><span>净空 = 中心线至表面距离 − 线缆外半径</span>');
    }
    const html = entries.join("");
    if (legend.dataset.last !== html) {
      legend.innerHTML = html;
      legend.dataset.last = html;
    }
  }

  function updateBase() {
    const wanted = baseCheck.checked && baseline;
    const at = wanted ? baseline.rows.get(key(...current.timeline[row])) : undefined;
    if (baseline) for (const span of Object.values(baseline.spans)) setGhost(span, at, at !== undefined);
    text(overlayStatus,baseMessage || (wanted && at === undefined ? "基准算例没有该轮次与帧号" : clearanceWarning));
    overlayStatus.hidden = !overlayStatus.textContent;
    updateLegend();
    requestDraw();
  }

  async function loadBase() {
    const id = desired.baselineId;
    baseCheck.disabled = !id || id===desired.id;
    baseCheck.closest("label").title = baseCheck.disabled ? "请先选择另一条已完成算例作为基准" : "";
    if (baseCheck.disabled) baseCheck.checked=false;
    if (baseRequest?.id !== id || !baseCheck.checked) {
      baseRequest?.abort(); baseRequest = null;
      baseMessage = "";
    }
    if (baseline && (baseline.id !== id || !baseCheck.checked)) {
      release(baseline); baseline = null;
    }
    if (!current || row<0) return;
    updateBase();
    if (!baseCheck.checked || baseline || baseRequest) return;
    const request = new AbortController();
    request.id = id;
    baseRequest = request;
    baseMessage = "正在载入同帧基准线形…";
    updateBase();
    try {
      const data = await getData(id,request.signal);
      if (request !== baseRequest) return;
      if (!ChronoModels.compatible(current.model, data.model)) throw new Error("基准的模型或分段与当前算例不同。");
      baseline = data;
      for (const name of spans) baseline.spans[name].ghost = makeCable(baseline.spans[name],name,0x0b729d);
      baseMessage = "";
    } catch (error) {
      if (request !== baseRequest) return;
      baseCheck.checked = false;
      baseMessage = `基准载入失败。${error.message}`;
    } finally {
      if (request === baseRequest) { baseRequest = null; updateBase(); fit(); }
    }
  }

  function recoverSurfacePoint(entry, kind, center) {
    if (entry.recovered !== undefined) return entry.recovered;
    const part = current.parts.find(item => item.kind === kind && item.name === entry.part);
    if (!part) return null;
    const triangle = new THREE.Triangle(), vertices = part.mesh.geometry.getAttribute("position");
    const candidate = new THREE.Vector3(), nearest = new THREE.Vector3();
    let best = Infinity;
    for (let index = 0; index < part.faces.length; index += 3) {
      triangle.setFromAttributeAndIndices(vertices, part.faces[index], part.faces[index + 1], part.faces[index + 2]);
      triangle.a.applyMatrix4(part.mesh.matrix);
      triangle.b.applyMatrix4(part.mesh.matrix);
      triangle.c.applyMatrix4(part.mesh.matrix);
      triangle.closestPointToPoint(center, candidate);
      const distance = center.distanceToSquared(candidate);
      if (distance < best) {
        best = distance;
        nearest.copy(candidate);
      }
    }
    entry.recovered = Number.isFinite(best) ? nearest : null;
    return entry.recovered;
  }

  function updateMarkers() {
    const highlights = new Map();
    for (const button of gapButtons) {
      const name = button.dataset.gap;
      const surface = button.dataset.surface;
      const {check, key, label, kind} = surfaces[surface];
      const span = current.spans[name];
      const entry = span[key]?.[row];
      const marker = markers.get(`${surface}/${name}`);
      const show = Boolean(entry && check.checked && (entry.hit || entry.warning || view===name));
      button.hidden = !show;
      marker.position = marker.surfacePoint = null;
      const active = show && focusedGap === surface && view === name;
      button.setAttribute("aria-pressed", String(active));
      marker.classList.toggle("active", active);
      if (show) {
        button.dataset.hit = marker.dataset.hit = String(entry.hit);
        button.dataset.warning = marker.dataset.warning = String(entry.warning);
        const gap = Math.abs(entry.gap)<0.005 && entry.gap!==0 ? number(entry.gap,2) : entry.gap.toFixed(2);
        const status = entry.hit ? "（干涉）" : entry.warning ? "（不足）" : "";
        const reading = `${label}净空 ${gap.replace("-", "−")} mm${status}`;
        const context = [entry.part, labels[name]].filter(Boolean).join(" · ");
        let detail = "";
        if (entry.point) {
          marker.position = new THREE.Vector3(...entry.point);
          const end = entry.surfacePoint ? new THREE.Vector3(...entry.surfacePoint) :
            focusedGap && view === name ? recoverSurfacePoint(entry, kind, marker.position) : null;
          const distance = 1000 * span.radius + entry.gap;
          if (end && Math.abs(1000 * end.distanceTo(marker.position) - distance) <= 0.01) marker.surfacePoint = end;
          if (active) {
            detail = marker.surfacePoint ? `中心线至表面 ${number(distance)} mm − 半径 ${number(1000 * span.radius)} mm` : "未能核对表面点，仅标出中心线位置";
            if (marker.surfacePoint && !entry.surfacePoint) detail += " · 回放补算";
            if (entry.crossing) detail = "中心线穿越表面 · 两点重合";
          }
        } else detail = "该记录未保存定位坐标";
        marker.dataset.reading = reading;
        const [value, part, note] = button.children;
        text(value, reading);
        text(part, context);
        text(note, detail);
        note.hidden = !detail;
        button.title = [reading, context, detail].filter(Boolean).join(" · ");
        button.setAttribute("aria-label", button.title);
        const id = `${kind}/${entry.part}`;
        highlights.set(id, Math.max(highlights.get(id) || 0, entry.hit ? 3 : entry.warning ? 2 : active ? 1 : 0));
      }
    }
    for (const part of current.parts) {
      const selected = part.kind === selectedObject?.kind && part.name === selectedObject.id;
      const level = highlights.get(`${part.kind}/${part.name}`) || 0;
      part.mesh.material.emissive.set(selected ? 0x006e87 : [0, 0x006447, 0xa65a00, 0xbe1919][level]);
      part.mesh.material.opacity = mode.value === "alpha" ? (selected || level ? .67 : .29) : 1;
    }
  }

  function anchorPosition(id) {
    const end = movingEnds.get(id);
    if (end) return getPoint(end.span, row, end.index, new THREE.Vector3());
    return new THREE.Vector3().fromArray(current.anchors[id], row * 3);
  }

  function inspect() {
    const sample = selectedSample;
    const point = selectedObject?.kind === "anchor" && current?.model.anchors.find(item => item.id === selectedObject.id);
    inspection.hidden = editing || (!sample && !point) || !current;
    sampleMarker.position = null;
    if (inspection.hidden) return;
    const heading = inspection.querySelector("strong");
    const detail = inspection.querySelector("div");
    if (point) {
      const coords = anchorPosition(point.id).toArray();
      const name = ChronoModels.anchorName(current.model, point.id);
      text(heading, `${name} · ${point.axis}`);
      const xyz = values => Array.from(values, value => (1000 * value).toFixed(2)).join(" / ") + " mm";
      const reference = current.anchors[point.id].subarray(row * 3, row * 3 + 3);
      text(detail, movingEnds.has(point.id) ? `实际端点 X / Y / Z  ${xyz(coords)}\n输入参考 X / Y / Z  ${xyz(reference)}` :
        `夹点世界坐标 X / Y / Z  ${xyz(coords)}`);
      return;
    }
    const {name,element,eta} = sample;
    const span = current.spans[name];
    if (!span.wrenches) {
      text(heading,`${labels[name]} ${ChronoModels.line(current.model, name).type === "fixed" ? "固定段" : "活动段"}`);
      text(detail,"无已保存的截面载荷。");
      return;
    }
    const relative = (eta+1)/2;
    const at = (span.count-1)*(element+relative)/span.elements;
    sampleMarker.position = getPoint(span,row,at,new THREE.Vector3());
    const offset = ((row*span.elements+element)*3 + eta+1)*6;
    const [fx,fy,fz,mx,my,mz] = span.wrenches.subarray(offset,offset+6);
    const arc = span.arc ? span.arc[element]*(1-relative) + span.arc[element+1]*relative : null;
    text(heading,`${labels[name]} · 单元 ${element+1} · η ${eta}${arc===null ? "" : ` · 参考弧长 ${(1000*arc).toFixed(1)} mm`}`);
    text(detail,[
      `局部力 Fx / Fy / Fz  ${[fx,fy,fz].map(v=>number(v)).join(" / ")} N`,
      `力矩 Mx / My / Mz  ${[mx,my,mz].map(v=>number(v*1000)).join(" / ")} mN·m`,
      `弹性轴向应变 ${span.ea ? number(fx/span.ea*100)+"%" : "—"} · 扭转率 ${span.gj ? number(mx/span.gj)+" rad/m" : "—"}`,
      `弹性弯曲曲率 ${span.ei ? number(Math.hypot(my,mz)/span.ei)+" m⁻¹" : "—"}`,
    ].join("\n"));
  }

  function pick(event,zoom) {
    if (!current || row<0) return;
    const rect = viewport.getBoundingClientRect();
    const mouse = new THREE.Vector2((event.clientX-rect.left)/rect.width*2-1,1-(event.clientY-rect.top)/rect.height*2);
    const point = new THREE.Vector3(), previous = new THREE.Vector3();
    let closest = Infinity, hit;
    for (const name of spans) {
      const span = current.spans[name];
      getPoint(span,row,0,previous).project(camera);
      for (let ring=1;ring<span.count;ring++) {
        getPoint(span,row,ring,point);
        const visibleRadius = span.radius*rect.height/(2*camera.position.distanceTo(point)*Math.tan(camera.fov*Math.PI/360));
        point.project(camera);
        const dx = (point.x-previous.x)*rect.width/2, dy = (point.y-previous.y)*rect.height/2;
        const mx = (mouse.x-previous.x)*rect.width/2, my = (mouse.y-previous.y)*rect.height/2;
        const ratio = Math.max(0,Math.min(1,(mx*dx+my*dy)/(dx*dx+dy*dy || 1)));
        const distance = Math.hypot(mx-ratio*dx,my-ratio*dy);
        if (distance<closest && distance<visibleRadius+6 && point.z>=-1 && point.z<=1) {
          closest = distance;
          const at = ring-1+ratio;
          const coordinate = at*span.elements/(span.count-1);
          const element = Math.min(Math.floor(coordinate),span.elements-1);
          hit = {name,element,eta:Math.round(2*(coordinate-element))-1,at};
        }
        previous.copy(point);
      }
    }
    if (hit) {
      selectedObject = null;
      selectedSample = hit;
      inspect();
      announce(hit.name);
      requestDraw();
    }
    if (!zoom) return;
    if (hit) getPoint(current.spans[hit.name],row,hit.at,point);
    else {
      raycaster.setFromCamera(mouse,camera);
      const overlaps = raycaster.intersectObjects(current.parts.map(part => part.mesh).filter(mesh => mesh.visible));
      if (!overlaps.length) return;
      point.copy(overlaps[0].point);
    }
    const delta = camera.position.clone().sub(controls.target).multiplyScalar(0.53);
    controls.target.copy(point);
    camera.position.copy(point).add(delta);
    controls.update();
  }

  function requestDraw() {
    if (!drawHandle) drawHandle = requestAnimationFrame(draw);
  }

  function drawAnchors() {
    const width = viewport.clientWidth, height = viewport.clientHeight;
    const points = [];
    for (const [id, button] of anchors) {
      const point = pointCheck.checked && anchorPosition(id).project(camera);
      button.hidden = button.leader.hidden = !point || Math.max(Math.abs(point.x), Math.abs(point.y), Math.abs(point.z)) > 1;
      if (button.hidden) continue;
      const selected = selectedObject?.kind === "anchor" && selectedObject.id === id;
      button.setAttribute("aria-pressed", String(selected));
      button.leader.classList.toggle("selected", selected);
      points.push({button, selected, x: width * (1 + point.x) / 2, y: height * (1 - point.y) / 2});
    }
    if (!points.length) return;
    const occupied = points.map(({x, y}) => ({left:x-6, right:x+6, top:y-6, bottom:y+6}));
    for (const node of [$(".cv-frame"), $(".cv-axes"), $(".cv-gaps"), overlayStatus]) {
      if (node.offsetWidth) occupied.push({left:node.offsetLeft, right:node.offsetLeft + node.offsetWidth,
        top:node.offsetTop, bottom:node.offsetTop + node.offsetHeight});
    }
    for (const point of points) {
      point.width = point.button.offsetWidth;
      point.height = point.button.offsetHeight;
    }
    points.sort((left, right) => Number(right.selected) - Number(left.selected));
    for (const {button, x, y, width:labelWidth, height:labelHeight} of points) {
      const left = Math.max(5, Math.min(width - labelWidth - 5, x - labelWidth / 2));
      let top;
      for (let offset = 18; offset < height; offset += labelHeight + 5) {
        top = [y - offset - labelHeight, y + offset].find(start => start >= 5 && start + labelHeight <= height - 5 &&
          !occupied.some(box => left < box.right + 4 && left + labelWidth + 4 > box.left &&
            start < box.bottom + 4 && start + labelHeight + 4 > box.top));
        if (top !== undefined) break;
      }
      const leader = button.leader;
      leader.style.left = `${x}px`;
      leader.style.top = `${y}px`;
      button.hidden = top === undefined;
      if (button.hidden) { leader.style.width = "0"; continue; }
      occupied.push({left, right:left + labelWidth, top, bottom:top + labelHeight});
      button.style.left = `${left}px`;
      button.style.top = `${top}px`;
      const dx = left + labelWidth / 2 - x, dy = top + labelHeight / 2 - y;
      leader.style.width = `${Math.hypot(dx, dy)}px`;
      leader.style.transform = `rotate(${Math.atan2(dy, dx)}rad)`;
    }
  }

  function draw() {
    drawHandle = null;
    if (!renderer || !current || row<0 || !viewport.clientWidth) return;
    renderer.render(scene,camera);
    drawMounts();
    drawAnchors();
    for (const marker of [...markers.values(), sampleMarker]) {
      const position = marker.position?.clone().project(camera);
      marker.hidden = !position || Math.max(Math.abs(position.x),Math.abs(position.y),Math.abs(position.z))>1;
      if (marker.hidden) continue;
      marker.style.left = `${50*(position.x+1)}%`;
      marker.style.top = `${50*(1-position.y)}%`;
      if (!marker.measure) continue;
      const end = marker.surfacePoint?.clone().project(camera);
      marker.measure.hidden = !end || Math.abs(end.z) > 1;
      if (marker.measure.hidden) {
        marker.classList.remove("cv-above");
        continue;
      }
      const dx = (end.x - position.x) * viewport.clientWidth / 2;
      const dy = (position.y - end.y) * viewport.clientHeight / 2;
      marker.measure.style.width = `${Math.hypot(dx, dy)}px`;
      marker.measure.style.setProperty("--angle", `${Math.atan2(dy, dx)}rad`);
      marker.classList.toggle("cv-above", dy > 5);
    }
    const inverse = camera.quaternion.clone().invert();
    axes.forEach((group,index) => {
      const vector = new THREE.Vector3().setComponent(index,1).applyQuaternion(inverse);
      const [line,label] = group.children;
      line.setAttribute("x2",vector.x*21);
      line.setAttribute("y2",-vector.y*21);
      label.setAttribute("x",vector.x*27);
      label.setAttribute("y",-vector.y*27);
    });
  }

  function resize() {
    if (!renderer) return;
    const width = viewport.clientWidth, height = viewport.clientHeight;
    if (!width || !height) return;
    camera.aspect = width/height;
    camera.updateProjectionMatrix();
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1,2));
    renderer.setSize(width,height,false);
    if (!manualCamera && target) fit();
    requestDraw();
  }

  function render(resetCamera=false) {
    if (!current) return;
    const pose = key(desired.cycle,desired.frame);
    row = desired.frame==null ? 0 : current.rows.get(pose) ?? -1;
    if (row < 0) {
      inspection.hidden = true;
      showMessage("该轮次没有保存指定帧，请选择其他回放帧。");
      return;
    }
    showMessage("");
    const [cycle,frame] = current.timeline[row];
    text($(".cv-frame"),`第 ${cycle} 轮 · F${frame}`);
    if (color !== "span" && !spans.some(name => current.spans[name].wrenches)) color = "span";
    const requested = desired[`${color}Limit`];
    scale = Number.isFinite(requested) && requested>0 ? requested : current.peaks[color] || 1;
    for (const button of optionButtons) {
      const pressed = button.dataset.camera===view || button.dataset.color===color;
      button.setAttribute("aria-pressed",pressed);
    }
    for (const part of current.parts) {
      part.mesh.matrix.fromArray(part.poses,row*16);
      part.mesh.matrixWorldNeedsUpdate=true;
    }
    if (resetCamera && focusedGap) {
      const {kind, key} = surfaces[focusedGap];
      const entry = current.spans[view]?.[key]?.[row];
      if (entry?.part) revealPart(kind, entry.part);
    }
    for (const name of spans) updateCable(current.spans[name],name);
    updateMounts();
    updateMarkers();
    if (resetCamera && focusedGap) $(".cv-gaps").scrollTop = 0;
    updateBase();
    if (resetCamera) fit(); else moveTarget();
    inspect();
    requestDraw();
  }

  function focus(span,field,section,surface) {
    if (!current) { pendingFocus = [span,field,section,surface]; return; }
    focusedGap = surface;
    if (surface) surfaces[surface].check.checked = true;
    if (spans.includes(span) || span === "overview") view=span;
    if (!editing) selectedObject = null;
    if (["fx","mz","span"].includes(field)) color=field;
    selectedSample=null;
    const element = section?.element-1;
    if (Number.isInteger(element) && element>=0 && element<current.spans[span]?.elements && [-1,0,1].includes(section.eta)) {
      selectedSample = {name:span,element,eta:section.eta};
    }
    render(true);
  }

  function reset() {
    mainRequest?.abort(); baseRequest?.abort();
    release(current); release(baseline);
    mainRequest = baseRequest = current = baseline = target = pendingFocus = null;
    selectedSample = null;
    selectedObject = materials = null;
    bindings = constraints = focusedGap = null;
    sections = [];
    mountLayer.replaceChildren();
    movingEnds.clear();
    baseMessage = clearanceWarning = "";
    view = "overview";
    row = -1;
    setLayers(false);
    partList.replaceChildren();
    for (const button of anchors.values()) button.hidden = button.leader.hidden = true;
    for (const marker of [...markers.values(), sampleMarker]) marker.hidden=true;
    for (const button of gapButtons) button.hidden=true;
    overlayStatus.hidden = inspection.hidden = true;
    text($(".cv-frame"),"");
    legend.replaceChildren(); delete legend.dataset.last;
  }

  function clear() {
    if (desired.id) reset();
    desired = {};
    root.hidden = true;
  }

  async function update(options) {
    if (!options?.id) return clear();
    root.hidden = false;
    const previous = desired;
    desired = {...options};
    if (options.id === previous.id) {
      if (!current) return;
      if (options.baselineId !== previous.baselineId) loadBase();
      if (["cycle","frame","fxLimit","mzLimit"].some(name=>options[name]!==previous[name])) render();
      return;
    }
    reset();
    showMessage(editing ? "正在载入初始走线与夹点…" : "正在载入三维网格和回放帧…");
    const request = new AbortController();
    mainRequest = request;
    try {
      const [,data] = await Promise.all([setup(),getData(options.id, request.signal, options.preview)]);
      if (request !== mainRequest) return;
      if (options.model && !ChronoModels.compatible(options.model, data.model)) throw new Error("预览的模型已改变，请重新载入。");
      current = data;
      configure(data);
      makeParts(current);
      resize();
      for (const name of spans) {
        const span = current.spans[name];
        span.box = new THREE.Box3();
        span.tube = makeCable(span,name);
        span.ghost = makeCable(span,name,0x9a6a22);
      }
      const missing = !spans.some(name=>current.spans[name].wrenches);
      for (const button of all('[data-color="fx"],[data-color="mz"]')) {
        button.disabled = missing;
        button.title = missing ? "此算例未保存截面数据" : "";
      }
      for (const {key,check} of Object.values(surfaces)) {
        check.disabled = !spans.some(name => current.spans[name][key]);
        check.closest("label").title = check.disabled ? "此算例未保存可用的净空标记" : "";
      }
      clearanceWarning = spans.map(name=>current.spans[name].warning).filter(Boolean).join(" · ");
      if (materials) diameters(materials);
      if (pendingFocus) focus(...pendingFocus); else render(true);
      pendingFocus = null;
      loadBase();
    } catch (error) {
      if (request !== mainRequest) return;
      request.abort();
      release(current); current = null;
      showMessage(error.message || "无法载入三维回放。",true);
    }
  }

  function setLayers(open) {
    layers.hidden = !open;
    $('[data-action="layers"]').setAttribute("aria-expanded", open);
  }
  function diameters(next) {
    materials = next;
    if (!current) return;
    for (const name of spans) {
      const cable = ChronoModels.owner(current.model, name);
      const diameter = next[cable.id]?.diameter_mm;
      if (diameter > 0 && Number.isFinite(Math.fround(diameter))) current.spans[name].radius = diameter / 2000;
    }
    if (row >= 0) render();
  }

  function selectObject(selection, zoom) {
    selectedObject = selection;
    if (selection.kind === "anchor") pointCheck.checked = true;
    if (selection.kind === "fixture" && zoom) mountCheck.checked = true;
    if (zoom && selection.kind === "span") return focus(selection.id);
    if (!current || row < 0) return;
    if (zoom && selection.kind === "anchor") {
      const point = anchorPosition(selection.id);
      camera.position.add(point.clone().sub(controls.target));
      controls.target.copy(point);
      manualCamera = true;
      controls.update();
    }
    if (zoom && ["fixture", "part"].includes(selection.kind)) {
      revealPart(selection.kind, selection.id);
      view = "overview";
    }
    render(zoom && selection.kind !== "anchor");
  }
  root.addEventListener("click",event=>{
    const button = event.target.closest("button");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "layers") return setLayers(layers.hidden);
    if (!layers.contains(button)) setLayers(false);
    if (action === "retry") {
      const options = desired;
      clear();
      return update(options);
    }
    if (!current) return;
    if (button.dataset.camera || button.dataset.gap) {
      const span = button.dataset.camera || button.dataset.gap;
      if (editing && button.dataset.camera === "overview") selectedObject = null;
      if (button.dataset.gap) {
        root.dispatchEvent(new CustomEvent("gapchange", {detail:{span, surface:button.dataset.surface}}));
        return;
      }
      focus(span);
      announce(span);
    } else if (button.dataset.color) {
      color = button.dataset.color;
      render();
    } else if (action === "dismiss") {
      selectedSample = selectedObject = null;
      inspect(); requestDraw();
    } else if (action === "show-all") {
      for (const part of current.parts) part.check.checked=true;
      if (mode.value === "off") mode.value="alpha";
      applyLayers();
    }
  });
  document.addEventListener("pointerdown",event=>{ if (!layers.hidden && !root.contains(event.target)) setLayers(false); });
  root.addEventListener("keydown",event=>{
    if (event.key==="Escape" && !layers.hidden) {
      setLayers(false);
      $('[data-action="layers"]').focus();
    }
  });
  mode.addEventListener("change",applyLayers);
  initialCheck.addEventListener("change",()=>render(true));
  for (const check of [gapCheck, fixtureCheck, mountCheck]) check.addEventListener("change",()=>render());
  pointCheck.addEventListener("change", requestDraw);
  baseCheck.addEventListener("change",()=>{loadBase();if (!baseCheck.checked) fit();});
  new ResizeObserver(resize).observe(viewport);
  clear();
  return { update, clear, focus, resize, selectObject, diameters, mounts };
}

window.ChronoViewer = createChronoViewer(document.getElementById("viewer"));
window.ChronoPreview = createChronoViewer(document.getElementById("model-viewer"), true);
