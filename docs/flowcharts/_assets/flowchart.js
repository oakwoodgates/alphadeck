/* Shared zero-dependency interactive flowchart engine (portable over file:// and http://).
 * Each page sets `window.FLOWCHART_DATA = { meta, overview, stats, stages, nodes, edges, scenarios, dataRows, decisionRows, codeRows, doc }`
 * (`doc` holds the Markdown-only text; this renderer ignores it, and `scripts/flowcharts.py` writes `<slug>.md` from the whole block)
 * and loads this script via `<script src="./_assets/flowchart.js"></script>`.
 */
(function () {
  "use strict";

  const DATA = window.FLOWCHART_DATA;
  if (!DATA) {
    console.error("Missing window.FLOWCHART_DATA");
    return;
  }

  const {
    meta,
    overview,
    stats = [],
    stages = [],
    nodes = [],
    edges = [],
    scenarios = [],
    dataRows = [],
    decisionRows = [],
    codeRows = [],
  } = DATA;

  const SVG_NS = "http://www.w3.org/2000/svg";
  const nodeMap = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const worldW = (meta && meta.worldWidth) || 1240;
  const worldH =
    (meta && meta.worldHeight) ||
    Math.max(...stages.map((s) => s.y + s.h), 800) + 32;

  function escapeHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function formatInlineCode(s) {
    return escapeHtml(s).replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  function el(tag, attrs, parent) {
    const n = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    }
    if (parent) parent.appendChild(n);
    return n;
  }

  function pointsToRoundedPath(pts, radius) {
    const rad = radius == null ? 9 : radius;
    if (pts.length < 2) return "";
    if (pts.length === 2) {
      return `M ${pts[0][0]} ${pts[0][1]} L ${pts[1][0]} ${pts[1][1]}`;
    }
    let d = `M ${pts[0][0]} ${pts[0][1]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const p0 = pts[i - 1],
        p1 = pts[i],
        p2 = pts[i + 1];
      const dx1 = p1[0] - p0[0],
        dy1 = p1[1] - p0[1];
      const dx2 = p2[0] - p1[0],
        dy2 = p2[1] - p1[1];
      const l1 = Math.hypot(dx1, dy1),
        l2 = Math.hypot(dx2, dy2);
      const r = Math.min(rad, l1 / 2, l2 / 2);
      const x1 = p1[0] - (dx1 / l1) * r,
        y1 = p1[1] - (dy1 / l1) * r;
      const x2 = p1[0] + (dx2 / l2) * r,
        y2 = p1[1] + (dy2 / l2) * r;
      d += ` L ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${p1[0]} ${p1[1]} ${x2.toFixed(1)} ${y2.toFixed(1)}`;
    }
    const last = pts[pts.length - 1];
    d += ` L ${last[0]} ${last[1]}`;
    return d;
  }

  // ==========================================================================
  // MOUNT APP SHELL
  // ==========================================================================

  document.title = `${meta.title} — Alpha Deck Flowchart`;
  document.body.classList.add("flow-page");

  const stagePillsHtml = stages
    .map(
      (s) =>
        `<button class="stage-pill" data-stage="${escapeHtml(s.id)}">${escapeHtml(s.shortLabel || s.label)}</button>`
    )
    .join("");

  const mdLinkHtml = meta.mdHref
    ? `<a class="md-link" href="${escapeHtml(meta.mdHref)}" title="Open agent-friendly Markdown companion">Agent .md</a>`
    : "";

  const statsHtml = stats
    .map(
      (st) =>
        `<div class="stat-box"><div class="stat-k">${escapeHtml(st.label)}</div><div class="stat-v">${formatInlineCode(st.value)}</div></div>`
    )
    .join("");

  document.body.innerHTML = `
    <div class="app">
      <header class="topbar">
        <div class="title-wrap">
          <a class="nav-back" href="./index.html">&larr; All Flowcharts</a>
          <span class="doc-badge">${escapeHtml(meta.badge || "SEC")}</span>
          <div class="title-text">
            <h1>${escapeHtml(meta.title)}</h1>
            <div class="sub">${escapeHtml(meta.subtitle || "")}</div>
          </div>
        </div>
        <div class="top-controls">
          <div class="view-tabs" role="tablist">
            <button class="view-tab active" data-view="flow">Flowchart</button>
            <button class="view-tab" data-view="data">Data Extracted</button>
            <button class="view-tab" data-view="decisions">Decisions &amp; Dials</button>
            <button class="view-tab" data-view="code">Code Map</button>
          </div>
          ${mdLinkHtml}
          <div class="search-box">
            <input id="searchInput" type="text" placeholder="Search node, field, dial..." autocomplete="off">
            <button id="searchClear" class="search-clear" title="Clear search">&times;</button>
          </div>
        </div>
      </header>

      <div class="tracebar" id="traceBar">
        <span class="trace-label">Trace Scenario:</span>
      </div>

      <main class="workspace" id="view-flow">
        <div class="canvas-area" id="canvasArea">
          <div class="stage-bar" id="stageBar">${stagePillsHtml}</div>

          <div class="stepper-bar" id="stepperBar">
            <div class="stepper-head">
              <span class="stepper-title" id="stepperTitle"></span>
              <span class="stepper-count" id="stepperCount"></span>
            </div>
            <div class="stepper-desc" id="stepperDesc"></div>
            <div class="stepper-actions">
              <button class="sbtn" id="stepPrev">&larr; Prev</button>
              <button class="sbtn" id="stepNext">Next &rarr;</button>
              <button class="sbtn close" id="stepClose">Clear Trace</button>
            </div>
          </div>

          <svg id="flowSvg" viewBox="0 0 ${worldW} ${worldH}" aria-label="${escapeHtml(meta.title)}">
            <defs>
              <marker id="arr" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="#475569"/>
              </marker>
              <marker id="arr-hi" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="#8ab4ff"/>
              </marker>
              <marker id="arr-green" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="#34c2a0"/>
              </marker>
              <marker id="arr-amber" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="#e0a23c"/>
              </marker>
              <marker id="arr-red" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="#ff5a6a"/>
              </marker>
            </defs>
            <g id="viewport"></g>
          </svg>

          <div class="zoom-bar">
            <button class="zbtn" id="zoomOut" title="Zoom out (-)">&minus;</button>
            <span class="zoom-readout" id="zoomReadout">100%</span>
            <button class="zbtn" id="zoomIn" title="Zoom in (+)">+</button>
            <button class="zbtn" id="zoomFit" title="Fit entire flowchart (0)">Fit All</button>
            <button class="zbtn" id="zoomWidth" title="Fit width">Fit Width</button>
          </div>

          <div class="legend-bar" id="legendBar" title="Click a kind to filter nodes">
            <span class="leg-item" data-kind="trigger"><span class="leg-swatch" style="background:#101b29;border-color:#3b82f6"></span>Trigger</span>
            <span class="leg-item" data-kind="external"><span class="leg-swatch" style="background:#21190e;border-color:#e0a23c"></span>SEC Fetch</span>
            <span class="leg-item" data-kind="process"><span class="leg-swatch" style="background:#121720;border-color:#475569"></span>Process</span>
            <span class="leg-item" data-kind="decision"><span class="leg-swatch" style="background:#191326;border-color:#9d76f8"></span>Decision</span>
            <span class="leg-item" data-kind="store"><span class="leg-swatch" style="background:#0e1e1a;border-color:#34c2a0"></span>Storage</span>
            <span class="leg-item" data-kind="skip"><span class="leg-swatch" style="background:#221216;border-color:#ef5365"></span>Drop / No-op</span>
            <span class="leg-item" data-kind="event"><span class="leg-swatch" style="background:#0e241b;border-color:#10b981"></span>Event</span>
            <span class="leg-item" data-kind="ui"><span class="leg-swatch" style="background:#181426;border-color:#8ab4ff"></span>UI / Consumer</span>
          </div>
        </div>

        <aside class="inspector" id="inspector">
          <div class="insp-head">
            <div>
              <div class="insp-kicker" id="inspKicker">OVERVIEW</div>
              <h2 class="insp-title" id="inspTitle">${escapeHtml(meta.title)}</h2>
              <div class="insp-stage" id="inspStage">Click any node or choose a trace scenario</div>
            </div>
          </div>
          <div class="insp-body" id="inspBody"></div>
        </aside>
      </main>

      <section class="ref-view" id="view-data">
        <div class="ref-inner">
          ${statsHtml ? `<div class="overview-grid">${statsHtml}</div>` : ""}
          <div class="ref-card">
            <h2>Fields Extracted &amp; Stored (click any row to jump to its node)</h2>
            <table class="ref-tbl" id="dataTable">
              <thead>
                <tr><th>Source Document</th><th>Raw Field</th><th>Stored Column</th><th>Rules &amp; Notes</th><th>Node</th></tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </section>

      <section class="ref-view" id="view-decisions">
        <div class="ref-inner">
          <div class="ref-card">
            <h2>Decisions, Screens &amp; Config Dials (click any row to jump to its node)</h2>
            <table class="ref-tbl" id="decisionsTable">
              <thead>
                <tr><th>Stage</th><th>Decision / Guard</th><th>Condition</th><th>Outcome</th><th>Config Knob</th><th>Node</th></tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </section>

      <section class="ref-view" id="view-code">
        <div class="ref-inner">
          <div class="ref-card">
            <h2>Code Map (click any row to jump to its node)</h2>
            <table class="ref-tbl" id="codeTable">
              <thead>
                <tr><th>Responsibility</th><th>Module</th><th>Key Symbols</th><th>Node</th></tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  `;

  // ==========================================================================
  // RENDER SVG GRAPH
  // ==========================================================================

  const viewport = document.getElementById("viewport");
  const stageLayer = el("g", { id: "stageLayer" }, viewport);
  const edgeLayer = el("g", { id: "edgeLayer" }, viewport);
  const nodeLayer = el("g", { id: "nodeLayer" }, viewport);
  const edgeLabelLayer = el("g", { id: "edgeLabelLayer" }, viewport);

  for (const s of stages) {
    const g = el("g", { "data-stage-id": s.id }, stageLayer);
    el("rect", { class: "stage-bg", x: s.x, y: s.y, width: s.w, height: s.h }, g);
    const t = el("text", { class: "stage-label", x: s.x + 16, y: s.y + 22 }, g);
    t.textContent = s.label;
    if (s.sub) {
      const sub = el("text", { class: "stage-sub", x: s.x + s.w - 16, y: s.y + 22, "text-anchor": "end" }, g);
      sub.textContent = s.sub;
    }
  }

  for (const e of edges) {
    const g = el("g", { class: "edge-group", "data-edge-id": e.id, "data-from": e.from, "data-to": e.to }, edgeLayer);
    el(
      "path",
      {
        class: "edge-path" + (e.dashed ? " dashed" : ""),
        d: pointsToRoundedPath(e.pts),
        "marker-end": "url(#arr)",
      },
      g
    );
    if (e.label && e.labelPos) {
      const lg = el(
        "g",
        { class: "edge-label-group", "data-edge-id": e.id },
        edgeLabelLayer
      );
      const padX = Math.max(28, Math.ceil(e.label.length * 6.2 + 16));
      el(
        "rect",
        {
          class: "edge-label-bg",
          x: e.labelPos[0] - padX / 2,
          y: e.labelPos[1] - 10,
          width: padX,
          height: 20,
        },
        lg
      );
      const lt = el("text", { class: "edge-label", x: e.labelPos[0], y: e.labelPos[1] }, lg);
      lt.textContent = e.label;
    }
  }

  for (const n of nodes) {
    const g = el(
      "g",
      {
        class: `node-group k-${n.kind}`,
        "data-node-id": n.id,
        "data-kind": n.kind,
        transform: `translate(${n.x}, ${n.y})`,
      },
      nodeLayer
    );
    el("rect", { class: "node-rect", width: n.w, height: n.h }, g);
    const k = el("text", { class: "node-kicker", x: 12, y: 18 }, g);
    k.textContent = n.kicker;
    const title = el("text", { class: "node-title", x: 12, y: 38 }, g);
    title.textContent = n.title;
    const sub = el("text", { class: "node-sub", x: 12, y: 56 }, g);
    const maxChars = Math.floor((n.w - 20) / 6.1);
    sub.textContent = n.sub.length > maxChars ? n.sub.slice(0, maxChars - 3) + "..." : n.sub;

    g.addEventListener("click", (ev) => {
      ev.stopPropagation();
      selectNode(n.id, false);
    });
  }

  // ==========================================================================
  // PAN & ZOOM
  // ==========================================================================

  const svg = document.getElementById("flowSvg");
  const canvasArea = document.getElementById("canvasArea");
  const zoomReadout = document.getElementById("zoomReadout");
  let cam = { x: 0, y: 0, s: 1 };
  let isPanning = false;
  let panStart = { x: 0, y: 0, cx: 0, cy: 0 };

  function applyTransform() {
    viewport.setAttribute(
      "transform",
      `translate(${cam.x.toFixed(1)}, ${cam.y.toFixed(1)}) scale(${cam.s.toFixed(3)})`
    );
    zoomReadout.textContent = Math.round(cam.s * 100) + "%";
  }

  function fitWidth() {
    const rect = canvasArea.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const s = Math.min(1.05, Math.max(0.45, (rect.width - 28) / worldW));
    cam.s = s;
    cam.x = (rect.width - worldW * s) / 2;
    cam.y = 48;
    svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    applyTransform();
  }

  function fitAll() {
    const rect = canvasArea.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const s = Math.min((rect.width - 36) / worldW, (rect.height - 90) / worldH);
    cam.s = Math.max(0.22, Math.min(1.2, s));
    cam.x = (rect.width - worldW * cam.s) / 2;
    cam.y = Math.max(44, (rect.height - worldH * cam.s) / 2);
    svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    applyTransform();
  }

  function focusRect(x, y, w, h, maxScale) {
    const rect = canvasArea.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const s = Math.min(maxScale || 1.05, (rect.width - 80) / w, (rect.height - 130) / h);
    cam.s = Math.max(0.4, s);
    cam.x = rect.width / 2 - (x + w / 2) * cam.s;
    cam.y = rect.height / 2 - (y + h / 2) * cam.s;
    applyTransform();
  }

  function zoomBy(factor, clientX, clientY) {
    const rect = canvasArea.getBoundingClientRect();
    const px = clientX != null ? clientX - rect.left : rect.width / 2;
    const py = clientY != null ? clientY - rect.top : rect.height / 2;
    const nextS = Math.max(0.2, Math.min(2.2, cam.s * factor));
    const wx = (px - cam.x) / cam.s;
    const wy = (py - cam.y) / cam.s;
    cam.s = nextS;
    cam.x = px - wx * cam.s;
    cam.y = py - wy * cam.s;
    applyTransform();
  }

  canvasArea.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      zoomBy(e.deltaY < 0 ? 1.12 : 0.89, e.clientX, e.clientY);
    },
    { passive: false }
  );

  canvasArea.addEventListener("mousedown", (e) => {
    if (e.target.closest(".stage-bar, .zoom-bar, .legend-bar, .stepper-bar, .node-group")) return;
    isPanning = true;
    canvasArea.classList.add("panning");
    panStart = { x: e.clientX, y: e.clientY, cx: cam.x, cy: cam.y };
  });
  window.addEventListener("mousemove", (e) => {
    if (!isPanning) return;
    cam.x = panStart.cx + (e.clientX - panStart.x);
    cam.y = panStart.cy + (e.clientY - panStart.y);
    applyTransform();
  });
  window.addEventListener("mouseup", () => {
    isPanning = false;
    canvasArea.classList.remove("panning");
  });
  svg.addEventListener("click", (e) => {
    if (e.target === svg || e.target.classList.contains("stage-bg")) {
      if (!activeScenario) clearSelection();
    }
  });

  document.getElementById("zoomIn").onclick = () => zoomBy(1.2);
  document.getElementById("zoomOut").onclick = () => zoomBy(0.83);
  document.getElementById("zoomFit").onclick = fitAll;
  document.getElementById("zoomWidth").onclick = fitWidth;

  window.addEventListener("resize", () => {
    const rect = canvasArea.getBoundingClientRect();
    if (rect.width && rect.height) svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
  });

  document.querySelectorAll(".stage-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      const s = stages.find((st) => st.id === btn.dataset.stage);
      if (s) focusRect(s.x, s.y, s.w, s.h, 0.98);
    });
  });

  // ==========================================================================
  // INSPECTOR, SCENARIOS, SEARCH & FILTERS
  // ==========================================================================

  let selectedNodeId = null;
  let activeScenario = null;
  let scenarioStepIdx = 0;
  let activeKindFilter = null;
  let searchQuery = "";

  const inspKicker = document.getElementById("inspKicker");
  const inspTitle = document.getElementById("inspTitle");
  const inspStage = document.getElementById("inspStage");
  const inspBody = document.getElementById("inspBody");

  function renderOverviewInspector() {
    inspKicker.textContent = "PIPELINE OVERVIEW";
    inspKicker.style.color = "var(--leader)";
    inspTitle.textContent = meta.title;
    inspStage.textContent = "Click any node on the canvas or trace a scenario above";
    const ov = overview || {};
    inspBody.innerHTML = `
      ${
        ov.description
          ? `<div><div class="insp-sec-h">What This Document Is</div><p class="insp-p">${formatInlineCode(ov.description)}</p></div>`
          : ""
      }
      <div>
        <div class="insp-sec-h">How to Use This Flowchart</div>
        <ul class="insp-list">
          <li><b>Click any node</b> to inspect exact fields extracted, decision rules, invariants, and source code.</li>
          <li><b>Pick a Trace Scenario</b> along the top strip to animate a real filing path and step through it node by node.</li>
          <li><b>Scroll to zoom, drag to pan</b>, or use the top-left Stage pills to jump directly to a phase.</li>
          <li><b>Click legend swatches</b> at bottom-right to isolate Decisions, SEC Fetches, Storage writes, or Drops.</li>
        </ul>
      </div>
      ${
        ov.invariants && ov.invariants.length
          ? `<div><div class="insp-sec-h">Key Invariants Enforced</div><div class="chip-row">${ov.invariants.map((i) => `<span class="inv-chip">${escapeHtml(i)}</span>`).join("")}</div></div>`
          : ""
      }
      ${
        ov.outputs && ov.outputs.length
          ? `<div><div class="insp-sec-h">Storage &amp; Output</div><ul class="insp-list">${ov.outputs.map((o) => `<li>${formatInlineCode(o)}</li>`).join("")}</ul></div>`
          : ""
      }
    `;
  }

  function renderNodeInspector(id) {
    const n = nodeMap[id];
    if (!n) return renderOverviewInspector();
    const st = stages.find((s) => s.id === n.stage);
    const incoming = edges.filter((e) => e.to === id);
    const outgoing = edges.filter((e) => e.from === id);

    inspKicker.textContent = n.kicker;
    inspKicker.style.color =
      {
        trigger: "var(--leader)",
        external: "var(--warm)",
        process: "var(--txt-2)",
        decision: "var(--purple)",
        store: "var(--manage)",
        skip: "var(--neg)",
        event: "#4ade80",
        ui: "var(--leader)",
      }[n.kind] || "var(--txt-2)";
    inspTitle.textContent = n.title;
    inspStage.textContent = st ? st.label : n.stage;

    let html = `
      <div>
        <div class="insp-sec-h">Summary</div>
        <p class="insp-p">${formatInlineCode(n.summary)}</p>
      </div>
    `;
    if (n.details && n.details.length) {
      html += `
        <div>
          <div class="insp-sec-h">Details &amp; Rules</div>
          <ul class="insp-list">${n.details.map((d) => `<li>${formatInlineCode(d)}</li>`).join("")}</ul>
        </div>
      `;
    }
    if (n.invariants && n.invariants.length) {
      html += `
        <div>
          <div class="insp-sec-h">Invariants &amp; Principles</div>
          <div class="chip-row">${n.invariants.map((i) => `<span class="inv-chip">${escapeHtml(i)}</span>`).join("")}</div>
        </div>
      `;
    }
    if (n.code && n.code.length) {
      html += `
        <div>
          <div class="insp-sec-h">Code References</div>
          <div style="display:flex;flex-direction:column;gap:5px">${n.code.map((c) => `<div class="code-pill">${escapeHtml(c)}</div>`).join("")}</div>
        </div>
      `;
    }
    if (incoming.length) {
      html += `
        <div>
          <div class="insp-sec-h">Incoming (${incoming.length})</div>
          <div class="nav-links">
            ${incoming
              .map((e) => {
                const src = nodeMap[e.from];
                return `<button class="nav-link-btn" data-jump="${src.id}"><span>&larr; ${escapeHtml(src.title)}</span>${e.label ? `<span class="nav-edge-tag">${escapeHtml(e.label)}</span>` : ""}</button>`;
              })
              .join("")}
          </div>
        </div>
      `;
    }
    if (outgoing.length) {
      html += `
        <div>
          <div class="insp-sec-h">Outgoing (${outgoing.length})</div>
          <div class="nav-links">
            ${outgoing
              .map((e) => {
                const dst = nodeMap[e.to];
                return `<button class="nav-link-btn" data-jump="${dst.id}"><span>${escapeHtml(dst.title)} &rarr;</span>${e.label ? `<span class="nav-edge-tag">${escapeHtml(e.label)}</span>` : ""}</button>`;
              })
              .join("")}
          </div>
        </div>
      `;
    }

    inspBody.innerHTML = html;
    inspBody.querySelectorAll("[data-jump]").forEach((btn) => {
      btn.addEventListener("click", () => selectNode(btn.dataset.jump, true));
    });
  }

  function updateGraphClasses() {
    const q = searchQuery.trim().toLowerCase();
    const nodeEls = document.querySelectorAll(".node-group");
    const edgeEls = document.querySelectorAll(".edge-group");
    const edgeLabelEls = document.querySelectorAll(".edge-label-group");
    const labelByEdge = Object.fromEntries(
      Array.from(edgeLabelEls).map((lg) => [lg.dataset.edgeId, lg])
    );

    const sc = activeScenario ? scenarios.find((s) => s.id === activeScenario) : null;
    const scStepSet = sc ? new Set(sc.steps) : null;
    const scEdgeSet = sc ? new Set(sc.edges) : null;
    const currentTraceNode = sc ? sc.steps[scenarioStepIdx] : null;

    const matchingSearch = new Set();
    if (q) {
      for (const n of nodes) {
        const hay = [
          n.id,
          n.kicker,
          n.title,
          n.sub,
          n.summary,
          ...(n.details || []),
          ...(n.code || []),
          ...(n.invariants || []),
        ]
          .join(" ")
          .toLowerCase();
        if (hay.includes(q)) matchingSearch.add(n.id);
      }
    }

    const neighborNodes = new Set();
    const neighborEdges = new Set();
    if (selectedNodeId && !sc) {
      neighborNodes.add(selectedNodeId);
      for (const e of edges) {
        if (e.from === selectedNodeId || e.to === selectedNodeId) {
          neighborEdges.add(e.id);
          neighborNodes.add(e.from);
          neighborNodes.add(e.to);
        }
      }
    }

    nodeEls.forEach((g) => {
      const id = g.dataset.nodeId;
      const kind = g.dataset.kind;
      g.classList.remove("selected", "dimmed", "search-hit", "trace-active", "trace-current");

      if (id === selectedNodeId) g.classList.add("selected");

      if (sc) {
        if (scStepSet.has(id)) {
          g.classList.add("trace-active");
          if (id === currentTraceNode) g.classList.add("trace-current");
        } else {
          g.classList.add("dimmed");
        }
      } else if (q) {
        if (matchingSearch.has(id)) g.classList.add("search-hit");
        else g.classList.add("dimmed");
      } else if (activeKindFilter) {
        if (kind !== activeKindFilter) g.classList.add("dimmed");
      } else if (selectedNodeId) {
        if (!neighborNodes.has(id)) g.classList.add("dimmed");
      }
    });

    edgeEls.forEach((g) => {
      const id = g.dataset.edgeId;
      const path = g.querySelector(".edge-path");
      const lg = labelByEdge[id];
      g.classList.remove("dimmed", "trace-active", "warn", "drop", "neighbor-edge");
      if (lg) lg.classList.remove("dimmed", "trace-active", "warn", "drop", "neighbor-edge");
      path.setAttribute("marker-end", "url(#arr)");

      if (sc) {
        if (scEdgeSet.has(id)) {
          g.classList.add("trace-active");
          if (lg) lg.classList.add("trace-active");
          if (sc.tone === "warn") {
            g.classList.add("warn");
            if (lg) lg.classList.add("warn");
            path.setAttribute("marker-end", "url(#arr-amber)");
          } else if (sc.tone === "drop") {
            g.classList.add("drop");
            if (lg) lg.classList.add("drop");
            path.setAttribute("marker-end", "url(#arr-red)");
          } else {
            path.setAttribute("marker-end", "url(#arr-green)");
          }
        } else {
          g.classList.add("dimmed");
          if (lg) lg.classList.add("dimmed");
        }
      } else if (q || activeKindFilter) {
        g.classList.add("dimmed");
        if (lg) lg.classList.add("dimmed");
      } else if (selectedNodeId) {
        if (neighborEdges.has(id)) {
          g.classList.add("neighbor-edge");
          if (lg) lg.classList.add("neighbor-edge");
          path.setAttribute("marker-end", "url(#arr-hi)");
        } else {
          g.classList.add("dimmed");
          if (lg) lg.classList.add("dimmed");
        }
      }
    });
  }

  function selectNode(id, center) {
    selectedNodeId = id;
    if (activeScenario) {
      const sc = scenarios.find((s) => s.id === activeScenario);
      const idx = sc ? sc.steps.indexOf(id) : -1;
      if (idx >= 0) {
        scenarioStepIdx = idx;
        updateStepperUI();
      }
    }
    renderNodeInspector(id);
    updateGraphClasses();
    if (center && nodeMap[id]) {
      const n = nodeMap[id];
      focusRect(n.x - 80, n.y - 60, n.w + 160, n.h + 120, 1.05);
    }
  }

  function clearSelection() {
    selectedNodeId = null;
    renderOverviewInspector();
    updateGraphClasses();
  }

  // Scenarios
  const traceBar = document.getElementById("traceBar");
  const stepperBar = document.getElementById("stepperBar");
  const stepperTitle = document.getElementById("stepperTitle");
  const stepperCount = document.getElementById("stepperCount");
  const stepperDesc = document.getElementById("stepperDesc");
  const stepPrev = document.getElementById("stepPrev");
  const stepNext = document.getElementById("stepNext");
  const stepClose = document.getElementById("stepClose");

  for (const sc of scenarios) {
    const b = document.createElement("button");
    b.className = "scenario-chip";
    b.dataset.sc = sc.id;
    b.innerHTML = `<span class="dot ${escapeHtml(sc.dot || "green")}"></span>${escapeHtml(sc.name)}`;
    b.addEventListener("click", () => {
      switchView("flow");
      if (activeScenario === sc.id) stopScenario();
      else startScenario(sc.id);
    });
    traceBar.appendChild(b);
  }

  function updateStepperUI() {
    const sc = scenarios.find((s) => s.id === activeScenario);
    if (!sc) {
      stepperBar.classList.remove("show", "warn", "drop");
      return;
    }
    stepperBar.classList.add("show");
    stepperBar.classList.toggle("warn", sc.tone === "warn");
    stepperBar.classList.toggle("drop", sc.tone === "drop");
    const curId = sc.steps[scenarioStepIdx];
    const curNode = nodeMap[curId];
    stepperTitle.textContent = sc.name;
    stepperCount.textContent = `Step ${scenarioStepIdx + 1} / ${sc.steps.length}`;
    stepperDesc.textContent =
      scenarioStepIdx === 0
        ? sc.summary
        : `At "${curNode.title}": ${curNode.summary.replace(/`/g, "")}`;
    stepPrev.disabled = scenarioStepIdx === 0;
    stepNext.disabled = scenarioStepIdx === sc.steps.length - 1;
  }

  function startScenario(scId) {
    activeScenario = scId;
    activeKindFilter = null;
    document.querySelectorAll(".leg-item").forEach((x) => x.classList.remove("active-filter"));
    scenarioStepIdx = 0;
    document.querySelectorAll(".scenario-chip").forEach((c) => {
      const sc = scenarios.find((s) => s.id === c.dataset.sc);
      c.classList.remove("active", "warn", "drop");
      if (c.dataset.sc === scId) {
        c.classList.add("active");
        if (sc.tone === "warn") c.classList.add("warn");
        if (sc.tone === "drop") c.classList.add("drop");
      }
    });
    const sc = scenarios.find((s) => s.id === scId);
    const firstId = sc.steps[0];
    selectedNodeId = firstId;
    renderNodeInspector(firstId);
    updateStepperUI();
    updateGraphClasses();
    const n = nodeMap[firstId];
    focusRect(n.x - 140, n.y - 80, n.w + 280, n.h + 220, 0.95);
  }

  function stopScenario() {
    activeScenario = null;
    document.querySelectorAll(".scenario-chip").forEach((c) => c.classList.remove("active", "warn", "drop"));
    updateStepperUI();
    clearSelection();
  }

  stepPrev.onclick = () => {
    const sc = scenarios.find((s) => s.id === activeScenario);
    if (!sc || scenarioStepIdx <= 0) return;
    scenarioStepIdx--;
    const id = sc.steps[scenarioStepIdx];
    selectedNodeId = id;
    renderNodeInspector(id);
    updateStepperUI();
    updateGraphClasses();
    const n = nodeMap[id];
    focusRect(n.x - 140, n.y - 80, n.w + 280, n.h + 220, 0.98);
  };
  stepNext.onclick = () => {
    const sc = scenarios.find((s) => s.id === activeScenario);
    if (!sc || scenarioStepIdx >= sc.steps.length - 1) return;
    scenarioStepIdx++;
    const id = sc.steps[scenarioStepIdx];
    selectedNodeId = id;
    renderNodeInspector(id);
    updateStepperUI();
    updateGraphClasses();
    const n = nodeMap[id];
    focusRect(n.x - 140, n.y - 80, n.w + 280, n.h + 220, 0.98);
  };
  stepClose.onclick = stopScenario;

  document.querySelectorAll(".leg-item").forEach((item) => {
    item.addEventListener("click", () => {
      if (activeScenario) stopScenario();
      const k = item.dataset.kind;
      if (activeKindFilter === k) {
        activeKindFilter = null;
        item.classList.remove("active-filter");
      } else {
        activeKindFilter = k;
        document.querySelectorAll(".leg-item").forEach((x) => x.classList.remove("active-filter"));
        item.classList.add("active-filter");
      }
      updateGraphClasses();
    });
  });

  const searchInput = document.getElementById("searchInput");
  const searchClear = document.getElementById("searchClear");
  searchInput.addEventListener("input", () => {
    searchQuery = searchInput.value;
    searchClear.classList.toggle("show", searchQuery.length > 0);
    if (activeScenario && searchQuery.trim()) stopScenario();
    updateGraphClasses();
  });
  searchClear.addEventListener("click", () => {
    searchInput.value = "";
    searchQuery = "";
    searchClear.classList.remove("show");
    updateGraphClasses();
  });

  function switchView(name) {
    document.querySelectorAll(".view-tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
    document.getElementById("view-flow").style.display = name === "flow" ? "grid" : "none";
    ["data", "decisions", "code"].forEach((v) => {
      document.getElementById("view-" + v).classList.toggle("active", v === name);
    });
    if (name === "flow") {
      const rect = canvasArea.getBoundingClientRect();
      if (rect.width && rect.height) svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    }
  }
  document.querySelectorAll(".view-tab").forEach((t) => {
    t.addEventListener("click", () => switchView(t.dataset.view));
  });

  function jumpToNodeFromTable(nodeId) {
    switchView("flow");
    if (activeScenario) stopScenario();
    setTimeout(() => selectNode(nodeId, true), 20);
  }

  // Reference Tables
  const dataTbody = document.querySelector("#dataTable tbody");
  for (const r of dataRows) {
    const tr = document.createElement("tr");
    tr.className = "clickable" + (r.ignored ? " ignored-row" : "");
    tr.innerHTML = `
      <td><code>${escapeHtml(r.src)}</code></td>
      <td><code>${escapeHtml(r.raw)}</code></td>
      <td><code>${escapeHtml(r.col)}</code></td>
      <td>${formatInlineCode(r.note)}</td>
      <td><span class="jump-badge">${escapeHtml(nodeMap[r.node].title)} &rarr;</span></td>
    `;
    tr.onclick = () => jumpToNodeFromTable(r.node);
    dataTbody.appendChild(tr);
  }

  const decTbody = document.querySelector("#decisionsTable tbody");
  for (const r of decisionRows) {
    const tr = document.createElement("tr");
    tr.className = "clickable";
    tr.innerHTML = `
      <td><b>${escapeHtml(r.stage)}</b></td>
      <td><b>${escapeHtml(r.name)}</b></td>
      <td>${formatInlineCode(r.cond)}</td>
      <td>${formatInlineCode(r.out)}</td>
      <td><code>${escapeHtml(r.dial)}</code></td>
      <td><span class="jump-badge">${escapeHtml(nodeMap[r.node].title)} &rarr;</span></td>
    `;
    tr.onclick = () => jumpToNodeFromTable(r.node);
    decTbody.appendChild(tr);
  }

  const codeTbody = document.querySelector("#codeTable tbody");
  for (const r of codeRows) {
    const tr = document.createElement("tr");
    tr.className = "clickable";
    tr.innerHTML = `
      <td><b>${escapeHtml(r.resp)}</b></td>
      <td><code>${escapeHtml(r.mod)}</code></td>
      <td><code>${escapeHtml(r.sym)}</code></td>
      <td><span class="jump-badge">${escapeHtml(nodeMap[r.node].title)} &rarr;</span></td>
    `;
    tr.onclick = () => jumpToNodeFromTable(r.node);
    codeTbody.appendChild(tr);
  }

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    if (document.activeElement === searchInput) {
      if (e.key === "Escape") {
        searchInput.blur();
        searchClear.click();
      }
      return;
    }
    if (e.key === "Escape") {
      if (activeScenario) stopScenario();
      else clearSelection();
    } else if (e.key === "+" || e.key === "=") {
      zoomBy(1.2);
    } else if (e.key === "-") {
      zoomBy(0.83);
    } else if (e.key === "0") {
      fitAll();
    } else if (e.key === "ArrowRight" && activeScenario) {
      stepNext.click();
    } else if (e.key === "ArrowLeft" && activeScenario) {
      stepPrev.click();
    }
  });

  // Boot
  renderOverviewInspector();
  requestAnimationFrame(() => fitWidth());
})();
