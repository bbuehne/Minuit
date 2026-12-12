// Minuit dependency graph (PC only). Draws /api/projects/<slug>/graph/<id> with
// Cytoscape, laid out left to right by each node's level: prerequisites on the
// left, the selected issue in the middle, what waits on it on the right.
// Labels are drawn on a canvas, so agent-written titles never become HTML.
// On narrow screens nothing loads: the indented lists are the phone view.
"use strict";

(function () {
  const box = document.getElementById("graph");
  if (!box || !window.matchMedia("(min-width: 1024px)").matches) return;

  const COLUMN = 260;
  const ROW = 70;
  let cy = null;

  function loadCytoscape() {
    if (window.cytoscape) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = box.dataset.cytoscape;
      s.onload = resolve;
      s.onerror = () => reject(new Error("could not load Cytoscape"));
      document.head.appendChild(s);
    });
  }

  function palette() {
    const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    return dark
      ? { text: "#e7e5e4", node: "#1c1917", border: "#57534e", edge: "#78716c", context: "#57534e" }
      : { text: "#1c1917", node: "#ffffff", border: "#a8a29e", edge: "#78716c", context: "#d6d3d1" };
  }

  function label(n) {
    const title = n.title || "";
    return `${n.id}\n${title.length > 44 ? title.slice(0, 43) + "…" : title}` +
      (n.collapsed ? `\n(+${n.collapsed} collapsed)` : "");
  }

  function elements(data) {
    // Stack the nodes of each level in a column; context links go below the selected issue.
    const rows = new Map();
    const nodes = data.nodes.map((n) => {
      const key = n.role === "context" ? "context" : n.level;
      const row = rows.get(key) || 0;
      rows.set(key, row + 1);
      const position = n.role === "context"
        ? { x: (row + 1) * COLUMN * 0.6, y: ROW * 3 + row * ROW * 0.6 }
        : { x: n.level * COLUMN, y: row * ROW };
      return { group: "nodes", data: { ...n, label: label(n) }, position,
        classes: [n.role, n.status, n.blocked ? "blocked" : "", n.ready ? "ready" : ""].join(" ") };
    });
    // Centre each column vertically on the selected issue.
    for (const node of nodes) {
      if (node.data.role === "context") continue;
      const count = rows.get(node.data.level) || 1;
      node.position.y -= ((count - 1) * ROW) / 2;
    }
    const edges = data.edges.map((e, i) => ({
      group: "edges",
      data: { id: `e${i}`, source: e.issue, target: e.on, kind: e.kind },
      classes: [e.kind === "blocks" ? "blocks" : e.kind === "parent" ? "parent" : "context",
        e.critical ? "critical" : ""].join(" "),
    }));
    return nodes.concat(edges);
  }

  function style() {
    const c = palette();
    return [
      { selector: "node", style: {
        shape: "round-rectangle", width: 220, height: 46, "background-color": c.node,
        "border-width": 1, "border-color": c.border, label: "data(label)", color: c.text,
        "font-size": 11, "text-wrap": "wrap", "text-max-width": 210, "text-valign": "center",
        "font-family": "Segoe UI, system-ui, sans-serif" } },
      { selector: "node.selected", style: { "border-width": 3, "border-color": "#0369a1" } },
      { selector: "node.blocked", style: { "border-color": "#dc2626" } },
      { selector: "node.ready", style: { "border-color": "#059669" } },
      { selector: "node.in_progress", style: { "background-color": "#e0f2fe", color: "#0c4a6e" } },
      { selector: "node.closed", style: { opacity: 0.45 } },
      { selector: "node.context", style: { "border-style": "dotted" } },
      { selector: "edge", style: {
        width: 1.5, "line-color": c.edge, "target-arrow-color": c.edge,
        "target-arrow-shape": "triangle", "curve-style": "bezier" } },
      { selector: "edge.parent", style: { "line-style": "dashed" } },
      { selector: "edge.context", style: {
        "line-style": "dotted", "line-color": c.context, "target-arrow-shape": "none" } },
      { selector: "edge.critical", style: {
        width: 4, "line-color": "#d97706", "target-arrow-color": "#d97706" } },
    ];
  }

  async function draw() {
    try {
      await loadCytoscape();
      const response = await fetch(box.dataset.src, { credentials: "same-origin" });
      if (!response.ok) throw new Error(`graph request failed (${response.status})`);
      const data = await response.json();
      const zoom = cy ? { zoom: cy.zoom(), pan: cy.pan() } : null;
      if (cy) cy.destroy();
      cy = window.cytoscape({
        container: box, elements: elements(data), style: style(),
        layout: { name: "preset", fit: !zoom, padding: 30 },
        minZoom: 0.2, maxZoom: 2, wheelSensitivity: 0.3,
      });
      if (zoom) { cy.zoom(zoom.zoom); cy.pan(zoom.pan); }  // keep the view across live refreshes
      cy.on("tap", "node", (evt) => {
        const id = evt.target.id();
        if (id !== data.issue.id) {
          window.location.href = box.dataset.explore.replace("__ID__", encodeURIComponent(id));
        }
      });
    } catch (err) {
      box.textContent = `Graph unavailable: ${err.message}. The lists below show the same data.`;
    }
  }

  draw();
  // live.js re-renders the lists after every change; redraw the graph with them.
  document.addEventListener("minuit:rerendered", draw);
})();
