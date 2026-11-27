/* Pulse KPI Analyst: front-end (vanilla JS + Chart.js) */
(() => {
  "use strict";

  // ------------------------------------------------------------ state & utils
  const state = {
    conversationId: null,
    busy: false,
    health: null,
    dashboard: null,
    charts: new Map(), // canvas id -> Chart
    renderers: [],     // re-run on theme change
  };
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const el = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "html") node.innerHTML = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) if (c != null) node.append(c.nodeType ? c : document.createTextNode(c));
    return node;
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const icon = (paths) => `<svg viewBox="0 0 24 24">${paths}</svg>`;
  const ICONS = {
    check: icon('<path d="M5 12l5 5L20 7"/>'),
    x: icon('<path d="M18 6L6 18M6 6l12 12"/>'),
    copy: icon('<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>'),
    download: icon('<path d="M12 3v12M7 10l5 5 5-5M5 21h14"/>'),
    up: icon('<path d="M7 10v11M3 10h4l4-7a2 2 0 0 1 3 2l-1 5h6a2 2 0 0 1 2 2l-2 7a2 2 0 0 1-2 2H7"/>'),
    down: icon('<path d="M17 14V3M21 14h-4l-4 7a2 2 0 0 1-3-2l1-5H5a2 2 0 0 1-2-2l2-7a2 2 0 0 1 2-2h10"/>'),
    spark: icon('<path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z"/>'),
    trash: icon('<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/>'),
    play: icon('<path d="M6 4l14 8-14 8z"/>'),
    sun: icon('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
    moon: icon('<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'),
    expand: icon('<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/>'),
  };

  const toast = (msg) => {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.remove("show"), 2200);
  };

  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail || detail; } catch (_) { /* ignore */ }
      throw new Error(detail);
    }
    return res.json();
  }

  // ------------------------------------------------------------ formatting
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const monthLabel = (m, long = false) => {
    if (typeof m !== "string" || !/^\d{4}-\d{2}$/.test(m)) return m;
    const [y, mo] = m.split("-");
    return long ? `${MONTHS[+mo - 1]} ${y}` : `${MONTHS[+mo - 1]} ’${y.slice(2)}`;
  };
  const fmtCurrency = (v, compact = true) => {
    if (v == null || isNaN(v)) return "—";
    const a = Math.abs(v), s = v < 0 ? "-" : "";
    if (!compact) return s + "$" + a.toLocaleString(undefined, { maximumFractionDigits: 2, minimumFractionDigits: 2 });
    if (a >= 1e9) return `${s}$${(a / 1e9).toFixed(2)}B`;
    if (a >= 1e6) return `${s}$${(a / 1e6).toFixed(2)}M`;
    if (a >= 1e4) return `${s}$${(a / 1e3).toFixed(1)}K`;
    return `${s}$${a.toLocaleString(undefined, { maximumFractionDigits: 2, minimumFractionDigits: 2 })}`;
  };
  const fmtNumber = (v) => (v == null || isNaN(v) ? "—" : Number(v).toLocaleString(undefined, { maximumFractionDigits: Math.abs(v) < 100 && !Number.isInteger(v) ? 2 : 0 }));
  const fmtValue = (v, format, compact = true) => {
    if (v == null) return "—";
    if (typeof v !== "number") return String(v);
    switch (format) {
      case "currency": return fmtCurrency(v, compact);
      case "percent_fraction": return `${(v * 100).toFixed(1)}%`;
      case "percent": return `${v.toFixed(1)}%`;
      default: return fmtNumber(v);
    }
  };
  // Mirrors app/charts.py:value_format so tables and charts agree.
  const columnFormat = (col, values) => {
    if (/rate|pct|percent|share|growth|margin|change|ratio|attainment/i.test(col)) {
      const nums = values.filter((v) => typeof v === "number").map(Math.abs);
      return nums.length && Math.max(...nums) <= 1.5 ? "percent_fraction" : "percent";
    }
    if (/revenue|spend|cac|value|price|target|amount|sales|aov|cost|ltv/i.test(col)) return "currency";
    return "number";
  };
  const prettyCol = (c) => c.replace(/_/g, " ").replace(/\b\w/g, (m) => m.toUpperCase()).replace(/\bPct\b/, "%").replace(/\bCac\b/, "CAC");

  // ------------------------------------------------------------ colors & charts
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const ENTITY_ORDER = ["North America", "Europe", "Asia Pacific", "Latin America", "Middle East & Africa",
    "Software", "Services", "Hardware", "Subscriptions", "Enterprise", "Mid-Market", "SMB"];
  const entitySlots = new Map(ENTITY_ORDER.map((name, i) => [name, (i % 5)]));
  ["Software", "Services", "Hardware", "Subscriptions"].forEach((n, i) => entitySlots.set(n, i));
  ["Enterprise", "Mid-Market", "SMB"].forEach((n, i) => entitySlots.set(n, i));
  const seriesColor = (i) => css(`--series-${(i % 8) + 1}`);
  const colorFor = (label, fallbackIndex) => seriesColor(entitySlots.has(label) ? entitySlots.get(label) : fallbackIndex);
  const alpha = (hex, a) => {
    const h = hex.replace("#", "");
    const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  };

  function chartDefaults() {
    Chart.defaults.font.family = css("--font");
    Chart.defaults.font.size = 11.5;
    Chart.defaults.color = css("--muted");
    Chart.defaults.borderColor = css("--grid");
    Chart.defaults.plugins.legend.labels.usePointStyle = true;
    Chart.defaults.plugins.legend.labels.pointStyle = "rectRounded";
    Chart.defaults.plugins.legend.labels.boxWidth = 8;
    Chart.defaults.plugins.legend.labels.boxHeight = 8;
    Chart.defaults.plugins.legend.labels.color = css("--text-2");
    Chart.defaults.plugins.tooltip.backgroundColor = css("--surface-solid");
    Chart.defaults.plugins.tooltip.titleColor = css("--text");
    Chart.defaults.plugins.tooltip.bodyColor = css("--text-2");
    Chart.defaults.plugins.tooltip.borderColor = css("--border-strong");
    Chart.defaults.plugins.tooltip.borderWidth = 1;
    Chart.defaults.plugins.tooltip.padding = 10;
    Chart.defaults.plugins.tooltip.cornerRadius = 10;
    Chart.defaults.plugins.tooltip.boxPadding = 4;
    Chart.defaults.plugins.tooltip.usePointStyle = true;
  }

  function mountChart(canvas, config) {
    const id = canvas.id || (canvas.id = "c" + Math.random().toString(36).slice(2));
    if (state.charts.has(id)) state.charts.get(id).destroy();
    const chart = new Chart(canvas, config);
    state.charts.set(id, chart);
    return chart;
  }

  /** Render a backend chart spec ({type, labels, datasets, format}) on a canvas. */
  function renderSpec(canvas, spec) {
    const fmt = spec.format || "number";
    const kind = spec.type;
    const labels = spec.labels.map((l) => monthLabel(l));
    const multi = spec.datasets.length > 1;
    const isLine = kind === "line" || kind === "area";
    const datasets = spec.datasets.map((d, i) => {
      const color = multi || kind === "doughnut" ? colorFor(d.label, i) : seriesColor(0);
      const base = { label: multi ? d.label : prettyCol(d.label), data: d.data };
      if (isLine) {
        return { ...base, borderColor: color, backgroundColor: kind === "area" || !multi ? alpha(color, 0.14) : color,
          fill: kind === "area" || !multi, borderWidth: 2, cubicInterpolationMode: "monotone", pointRadius: spec.labels.length > 18 ? 0 : 2.5,
          pointHoverRadius: 5, pointBackgroundColor: color, pointBorderColor: css("--surface-solid"), pointBorderWidth: 2 };
      }
      if (kind === "doughnut") {
        return { ...base, backgroundColor: spec.labels.map((l, j) => colorFor(l, j)), borderColor: css("--surface-solid"), borderWidth: 2, hoverOffset: 6 };
      }
      const barColors = !multi && spec.datasets[0].data.some((v) => typeof v === "number" && v < 0)
        ? d.data.map((v) => (v < 0 ? css("--series-8") : color)) : color;
      const stackedBar = kind === "stacked_bar";
      return { ...base, backgroundColor: barColors, borderRadius: stackedBar ? 3 : 4, borderSkipped: stackedBar ? false : "start",
        borderColor: css("--surface-solid"), borderWidth: stackedBar ? 1.5 : 0, maxBarThickness: 44, categoryPercentage: 0.75 };
    });
    const valueAxis = { grid: { color: css("--grid") }, border: { display: false },
      ticks: { callback: (v) => fmtValue(v, fmt), maxTicksLimit: 6 }, beginAtZero: !isLine || fmt !== "currency" };
    const catAxis = { grid: { display: false }, border: { display: false }, ticks: { autoSkip: true, maxRotation: 0 } };
    const horizontal = kind === "hbar";
    const stacked = kind === "stacked_bar";
    const config = {
      type: isLine ? "line" : kind === "doughnut" ? "doughnut" : "bar",
      data: { labels, datasets },
      options: {
        responsive: true, maintainAspectRatio: false, animation: { duration: 500 },
        indexAxis: horizontal ? "y" : "x",
        interaction: isLine ? { mode: "index", intersect: false } : { mode: "nearest", intersect: true },
        plugins: {
          legend: { display: multi || kind === "doughnut", position: kind === "doughnut" ? "right" : "top", align: "end" },
          tooltip: { callbacks: { label: (ctx) => {
            const v = ctx.raw;
            return ` ${ctx.dataset.label && (multi || kind === "doughnut") ? (kind === "doughnut" ? ctx.label : ctx.dataset.label) + ": " : ""}${fmtValue(v, fmt, false)}`;
          } } },
        },
        cutout: kind === "doughnut" ? "64%" : undefined,
        scales: kind === "doughnut" ? {} : horizontal
          ? { x: { ...valueAxis, stacked }, y: { ...catAxis, stacked } }
          : { x: { ...catAxis, stacked }, y: { ...valueAxis, stacked } },
      },
    };
    return mountChart(canvas, config);
  }

  // ------------------------------------------------------------ theme
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    try { localStorage.setItem("pulse-theme", theme); } catch (_) { /* storage unavailable */ }
    $("#themeBtn").innerHTML = theme === "dark" ? ICONS.sun : ICONS.moon;
    chartDefaults();
    state.renderers.forEach((fn) => fn());
  }
  function initTheme() {
    let saved = null;
    try { saved = localStorage.getItem("pulse-theme"); } catch (_) { /* ignore */ }
    applyTheme(saved || "dark");
    $("#themeBtn").addEventListener("click", () => {
      applyTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
    });
  }

  // ------------------------------------------------------------ views
  const VIEW_TITLES = {
    overview: ["Business overview", "Monthly KPIs across regions, products and customers"],
    analyst: ["Ask the analyst", "Natural-language questions answered with live SQL"],
    data: ["Data dictionary", "Tables and views the analyst can query (read-only)"],
  };
  function showView(name) {
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
    $$(".nav-item").forEach((n) => n.classList.toggle("active", n.dataset.view === name));
    const [t, s] = VIEW_TITLES[name];
    $("#pageTitle").textContent = t;
    $("#pageSubtitle").textContent = s;
    $("#sidebar").classList.remove("open");
    if (name === "data") loadSchema();
    if (name === "analyst") setTimeout(() => $("#input").focus(), 50);
    // Charts inside hidden views need a resize once visible.
    requestAnimationFrame(() => state.charts.forEach((c) => c.resize()));
  }

  // ------------------------------------------------------------ overview
  function deltaBadge(tile) {
    if (tile.change == null) return el("span", { class: "delta flat" }, "n/a");
    const up = tile.change > 0;
    const flat = Math.abs(tile.change) < 0.05;
    const good = flat ? "flat" : (up === tile.higher_is_better ? "good" : "bad");
    const arrow = flat ? "→" : up ? "▲" : "▼";
    const val = tile.change_unit === "pts" ? `${Math.abs(tile.change).toFixed(1)} pts` : `${Math.abs(tile.change).toFixed(1)}%`;
    return el("span", { class: `delta ${good}`, title: "vs previous month" }, `${arrow} ${val}`);
  }

  function renderTiles(d) {
    const wrap = $("#tiles");
    wrap.innerHTML = "";
    d.tiles.forEach((tile, i) => {
      const canvas = el("canvas", { id: `spark-${tile.key}` });
      const node = el("div", { class: "tile", tabindex: "0", role: "button",
        title: `Ask: how has ${tile.label.toLowerCase()} trended?`,
        onclick: () => ask(`How has ${tile.key === "target_attainment" ? "revenue vs target" : tile.label.toLowerCase()} trended over the last 12 months?`) },
        el("div", { class: "tile-label" }, el("span", {}, tile.label)),
        el("div", { class: "tile-value" }, fmtValue(tile.value, tile.format)),
        el("div", { class: "tile-meta" }, deltaBadge(tile), el("span", {}, "vs " + monthLabel(d.previous_month))),
        el("div", { class: "spark" }, canvas));
      node.addEventListener("keydown", (e) => { if (e.key === "Enter") node.click(); });
      wrap.append(node);
      const color = tile.higher_is_better === (tile.change >= 0) ? css("--good") : css("--bad");
      mountChart(canvas, {
        type: "line",
        data: { labels: tile.spark_labels.map((m) => monthLabel(m, true)), datasets: [{ data: tile.spark, borderColor: color, borderWidth: 2,
          backgroundColor: (ctx) => {
            const { chart } = ctx;
            if (!chart.chartArea) return alpha(color, 0.1);
            const g = chart.ctx.createLinearGradient(0, chart.chartArea.top, 0, chart.chartArea.bottom);
            g.addColorStop(0, alpha(color, 0.28)); g.addColorStop(1, alpha(color, 0));
            return g;
          }, fill: true, pointRadius: 0, pointHoverRadius: 3, tension: 0.35 }] },
        options: { responsive: true, maintainAspectRatio: false, animation: { duration: 600 + i * 60 },
          plugins: { legend: { display: false }, tooltip: { enabled: true, displayColors: false, callbacks: { label: (c) => fmtValue(c.raw, tile.format, false) } } },
          interaction: { mode: "index", intersect: false },
          scales: { x: { display: false }, y: { display: false } } },
      });
    });
  }

  function renderOverview() {
    const d = state.dashboard;
    if (!d) return;
    renderTiles(d);
    const c = d.charts;
    // Revenue by region: stacked bars per month, color follows region.
    renderSpec($("#regionChart"), { type: "stacked_bar", labels: c.revenue_by_region.labels, format: "currency",
      datasets: c.revenue_by_region.series.map((s) => ({ label: s.label, data: s.data })) });
    renderSpec($("#mixChart"), { type: "doughnut", labels: c.category_mix.labels, format: "currency",
      datasets: [{ label: "Revenue", data: c.category_mix.data }] });
    $("#mixSub").textContent = `${monthLabel(c.category_mix.period_start, true)} – ${monthLabel(c.category_mix.period_end, true)}`;
    renderSpec($("#revenueChart"), { type: "area", labels: c.revenue_trend.labels, format: "currency",
      datasets: [{ label: "revenue", data: c.revenue_trend.revenue }] });
    renderSpec($("#churnChart"), { type: "line", labels: c.revenue_trend.labels, format: "percent_fraction",
      datasets: [{ label: "churn_rate", data: c.revenue_trend.churn_rate }] });
    renderSpec($("#productChart"), { type: "hbar", labels: c.top_products.labels, format: "currency",
      datasets: [{ label: "revenue", data: c.top_products.data }] });
    $("#topSub").textContent = monthLabel(d.latest_month, true);
    $("#scoreSub").textContent = `${monthLabel(d.latest_month, true)} · revenue, target attainment and churn by region`;

    const maxRev = Math.max(...c.regions_latest.map((r) => r.revenue));
    const table = $("#regionTable");
    table.innerHTML = "";
    table.append(el("thead", {}, el("tr", {}, el("th", {}, "Region"), el("th", { class: "num" }, "Revenue"),
      el("th", { class: "num" }, "Target attainment"), el("th", { class: "num" }, "Churn rate"))));
    const tbody = el("tbody");
    c.regions_latest.forEach((r, i) => {
      const att = r.attainment;
      tbody.append(el("tr", {},
        el("td", {}, el("span", { class: "swatch", style: `background:${colorFor(r.region, i)}` }), r.region),
        el("td", { class: "num" }, el("div", { class: "bar-cell" },
          el("div", { class: "bar", style: `width:${Math.round((r.revenue / maxRev) * 120)}px; background:${colorFor(r.region, i)}` }),
          fmtCurrency(r.revenue))),
        el("td", { class: "num" }, el("span", { class: `delta ${att >= 1 ? "good" : "bad"}` }, `${att >= 1 ? "✓" : "!"} ${(att * 100).toFixed(1)}%`)),
        el("td", { class: "num" }, `${(r.churn_rate * 100).toFixed(1)}%`)));
    });
    table.append(tbody);
  }

  async function loadOverview() {
    try {
      state.dashboard = await api("/api/dashboard");
      renderOverview();
    } catch (e) {
      $("#tiles").innerHTML = `<div class="card span-3">Could not load the dashboard: ${esc(e.message)}</div>`;
    }
  }

  // ------------------------------------------------------------ markdown & SQL
  function inlineMd(s) {
    return esc(s)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*\w])\*([^*\n]+)\*(?!\w)/g, "$1<em>$2</em>")
      .replace(/(^|[^\w])_([^_\n]+)_(?!\w)/g, "$1<em>$2</em>");
  }
  function markdown(text) {
    const lines = String(text || "").split("\n");
    let html = "", list = null, para = [];
    const flushPara = () => { if (para.length) { html += `<p>${inlineMd(para.join(" "))}</p>`; para = []; } };
    const flushList = () => { if (list) { html += `<${list.tag}>${list.items.map((i) => `<li>${inlineMd(i)}</li>`).join("")}</${list.tag}>`; list = null; } };
    for (const raw of lines) {
      const line = raw.trimEnd();
      const ul = line.match(/^\s*[-*•]\s+(.*)$/);
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      const h = line.match(/^#{1,4}\s+(.*)$/);
      if (ul || ol) {
        flushPara();
        const tag = ul ? "ul" : "ol";
        if (!list || list.tag !== tag) { flushList(); list = { tag, items: [] }; }
        list.items.push((ul || ol)[1]);
      } else if (h) {
        flushPara(); flushList();
        html += `<p><strong>${inlineMd(h[1])}</strong></p>`;
      } else if (!line.trim()) {
        flushPara(); flushList();
      } else {
        flushList();
        para.push(line);
      }
    }
    flushPara(); flushList();
    return html;
  }

  const SQL_KW = /\b(SELECT|FROM|WHERE|GROUP|BY|ORDER|LIMIT|WITH|AS|AND|OR|NOT|IN|IS|NULL|JOIN|LEFT|RIGHT|INNER|OUTER|ON|USING|UNION|ALL|DISTINCT|CASE|WHEN|THEN|ELSE|END|BETWEEN|LIKE|HAVING|DESC|ASC|OVER|PARTITION|ROWS|PRECEDING|FOLLOWING|CURRENT|ROW|EXCEPT|INTERSECT|CROSS|LAG|LEAD)\b/gi;
  const SQL_FN = /\b(SUM|COUNT|AVG|MIN|MAX|ROUND|COALESCE|NULLIF|SUBSTR|STRFTIME|CAST|ABS|IFNULL|DATE|RANK|DENSE_RANK|ROW_NUMBER)\s*(?=\()/gi;
  function highlightSQL(sql) {
    // Tokenize strings/comments first so keywords inside them aren't colored.
    const parts = [];
    const re = /('(?:[^']|'')*')|(--[^\n]*)/g;
    let last = 0, m;
    while ((m = re.exec(sql))) {
      parts.push({ t: "code", v: sql.slice(last, m.index) });
      parts.push({ t: m[1] ? "str" : "cm", v: m[0] });
      last = re.lastIndex;
    }
    parts.push({ t: "code", v: sql.slice(last) });
    return parts.map((p) => {
      if (p.t === "str") return `<span class="sql-str">${esc(p.v)}</span>`;
      if (p.t === "cm") return `<span class="sql-cm">${esc(p.v)}</span>`;
      return esc(p.v)
        .replace(SQL_FN, (f) => `<span class="sql-fn">${f}</span>`)
        .replace(SQL_KW, (k) => `<span class="sql-kw">${k.toUpperCase()}</span>`)
        .replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="sql-num">$1</span>');
    }).join("");
  }

  // ------------------------------------------------------------ result tables
  function buildTable(result) {
    const formats = result.columns.map((c, i) => columnFormat(c, result.rows.map((r) => r[i])));
    // Long "metric | value" tables mix units per row: format each row by its metric name instead.
    const rowFormat = /^(metric|kpi|measure|name)$/i.test(result.columns[0]) && result.rows.every((r) => typeof r[0] === "string")
      ? (r) => columnFormat(r[0], [r.slice(1).find((v) => typeof v === "number")]) : null;
    const numeric = result.columns.map((_, i) => result.rows.some((r) => typeof r[i] === "number"));
    let sortCol = -1, asc = true;
    const table = el("table", { class: "data-table" });
    const draw = () => {
      table.innerHTML = "";
      const rows = [...result.rows];
      if (sortCol >= 0) rows.sort((a, b) => {
        const x = a[sortCol], y = b[sortCol];
        if (x == null) return 1; if (y == null) return -1;
        return (x > y ? 1 : x < y ? -1 : 0) * (asc ? 1 : -1);
      });
      const head = el("tr");
      result.columns.forEach((c, i) => head.append(el("th", { class: numeric[i] ? "num" : "", title: "Sort",
        onclick: () => { asc = sortCol === i ? !asc : !numeric[i]; sortCol = i; draw(); } },
        prettyCol(c) + (sortCol === i ? (asc ? " ↑" : " ↓") : ""))));
      table.append(el("thead", {}, head));
      const body = el("tbody");
      rows.forEach((r) => body.append(el("tr", {}, ...r.map((v, i) =>
        el("td", { class: numeric[i] ? "num" : "" }, numeric[i] ? fmtValue(v, rowFormat && i > 0 ? rowFormat(r) : formats[i], false) : monthLabel(v ?? "—", true))))));
      table.append(body);
    };
    draw();
    return table;
  }

  function downloadCSV(result) {
    const go = (blob) => {
      const a = el("a", { href: URL.createObjectURL(blob), download: `kpi-result-${result.result_id || "export"}.csv` });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    };
    // Prefer the server export (full result); fall back to the rows we have locally.
    fetch(`/api/results/${result.result_id}.csv`).then((r) => {
      if (!r.ok) throw new Error();
      return r.blob();
    }).then(go).catch(() => {
      const q = (v) => (v == null ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
      const csv = [result.columns.map(q).join(","), ...result.rows.map((r) => r.map(q).join(","))].join("\n");
      go(new Blob([csv], { type: "text/csv" }));
    });
    toast("CSV downloaded");
  }

  // ------------------------------------------------------------ assistant message rendering
  const stepIcon = (s) => s === "ok" ? ICONS.check : s === "err" ? ICONS.x : '<div class="spinner"></div>';

  function createAssistantMessage() {
    const steps = el("div", { class: "steps" });
    const answer = el("div", { class: "answer" });
    const extras = el("div");
    const body = el("div", { class: "ai-body" }, steps, answer, extras);
    const node = el("div", { class: "msg-ai" }, el("div", { class: "avatar", html: ICONS.spark }), body);
    return { node, steps, answer, extras, stepMap: new Map() };
  }

  function addStep(msg, id, label, status = "run") {
    const row = el("div", { class: `step ${status}` },
      el("span", { class: "ic", html: stepIcon(status) }), el("span", { class: "lbl" }, label), el("span", { class: "meta" }));
    msg.steps.append(row);
    if (id) msg.stepMap.set(id, row);
    return row;
  }
  function finishStep(row, ok, meta) {
    if (!row) return;
    row.className = `step ${ok ? "ok" : "err"}`;
    $(".ic", row).innerHTML = stepIcon(ok ? "ok" : "err");
    if (meta) $(".meta", row).textContent = meta;
  }
  function collapseSteps(msg, steps) {
    const rows = $$(".step", msg.steps);
    if (!rows.length) return;
    const failed = steps.filter((s) => !s.ok).length;
    const queries = steps.filter((s) => s.tool === "run_sql").length;
    const label = `${steps.length} step${steps.length === 1 ? "" : "s"} · ${queries} quer${queries === 1 ? "y" : "ies"}` +
      (failed ? ` · ${failed} retried` : "") + " — show details";
    const summary = el("div", { class: "step summary ok" }, el("span", { class: "ic", html: ICONS.check }), el("span", { class: "lbl" }, label));
    summary.addEventListener("click", () => {
      msg.steps.classList.toggle("collapsed");
      $(".lbl", summary).textContent = msg.steps.classList.contains("collapsed") ? label : label.replace("show", "hide");
    });
    msg.steps.prepend(summary);
    msg.steps.classList.add("collapsed");
  }

  function renderTurnExtras(msg, turn) {
    msg.extras.innerHTML = "";
    if (turn.result && turn.result.columns.length) {
      msg.extras.append(buildResultPanel(turn));
    }
    const foot = el("div", { class: "ai-foot" });
    if (turn.follow_ups && turn.follow_ups.length) {
      const fu = el("div", { class: "followups" }, ...turn.follow_ups.map((q) =>
        el("button", { class: "chip", onclick: () => ask(q) }, q)));
      msg.extras.append(fu);
    }
    foot.append(el("span", { class: "badge" }, turn.mode === "claude" ? `Claude · ${turn.model}` : "Offline engine"));
    if (turn.elapsed_ms != null) foot.append(el("span", { class: "badge" }, `${(turn.elapsed_ms / 1000).toFixed(1)}s`));
    if (turn.id) {
      const fb = el("div", { class: "fb" });
      const mk = (rating, ic, title) => {
        const b = el("button", { class: `icon-btn${turn.feedback === rating ? " on" : ""}`, title, html: ic, "aria-label": title });
        b.addEventListener("click", async () => {
          try {
            await api(`/api/turns/${turn.id}/feedback`, { method: "POST", body: JSON.stringify({ rating }) });
            turn.feedback = rating;
            $$(".icon-btn", fb).forEach((x) => x.classList.remove("on"));
            b.classList.add("on");
            toast("Thanks for the feedback");
          } catch (e) { toast(e.message); }
        });
        return b;
      };
      fb.append(mk(1, ICONS.up, "Helpful"), mk(-1, ICONS.down, "Not helpful"));
      foot.append(fb);
    }
    msg.extras.append(foot);
  }

  function buildResultPanel(turn) {
    let result = turn.result;
    let chartSpec = turn.chart;
    const panes = {};
    const tabs = {};
    const bar = el("div", { class: "result-bar" });
    const wrap = el("div", { class: "result" }, bar);
    const title = el("span", { class: "result-title" },
      `${result.title || "Result"} · ${result.row_count.toLocaleString()} row${result.row_count === 1 ? "" : "s"}`);
    const order = chartSpec ? ["chart", "table", "sql", "trace"] : ["table", "sql", "trace"];
    const names = { chart: "Chart", table: "Table", sql: "SQL", trace: "Steps" };
    const select = (name) => {
      Object.entries(tabs).forEach(([k, t]) => t.classList.toggle("active", k === name));
      Object.entries(panes).forEach(([k, p]) => p.classList.toggle("active", k === name));
      if (name === "chart") drawChart();
    };
    order.forEach((name) => {
      tabs[name] = el("button", { class: "tab", onclick: () => select(name) }, names[name]);
      bar.append(tabs[name]);
    });
    bar.append(title);
    const actions = el("div", { class: "result-actions" },
      el("button", { class: "icon-btn", title: "Copy SQL", "aria-label": "Copy SQL", html: ICONS.copy, onclick: () => {
        navigator.clipboard?.writeText(result.sql).then(() => toast("SQL copied"), () => toast("Copy failed"));
      } }),
      el("button", { class: "icon-btn", title: "Download CSV", "aria-label": "Download CSV", html: ICONS.download,
        onclick: () => downloadCSV(result) }));
    bar.append(actions);

    // Chart
    const canvas = el("canvas");
    panes.chart = el("div", { class: "pane" }, el("div", { class: "chart-box" }, canvas));
    let drawn = false;
    const drawChart = () => {
      if (!chartSpec) return;
      renderSpec(canvas, chartSpec);
      drawn = true;
    };
    state.renderers.push(() => { if (drawn && document.body.contains(canvas)) drawChart(); });

    // Table
    panes.table = el("div", { class: "pane" }, el("div", { class: "table-wrap" }, buildTable(result)));

    // SQL (editable + re-run)
    const code = el("pre", { class: "sql-block", contenteditable: "true", spellcheck: "false", html: highlightSQL(result.sql) });
    code.addEventListener("blur", () => { code.innerHTML = highlightSQL(code.innerText); });
    const runBtn = el("button", { class: "btn", html: `${ICONS.play} Run edited SQL` });
    runBtn.addEventListener("click", async () => {
      runBtn.disabled = true;
      try {
        const res = await api("/api/sql", { method: "POST", body: JSON.stringify({ sql: code.innerText }) });
        result = res.result;
        chartSpec = res.chart;
        panes.table.firstChild.replaceChildren(buildTable(result));
        title.textContent = `Custom query · ${result.row_count.toLocaleString()} rows`;
        if (!tabs.chart && chartSpec) toast("Result updated — chart available on reload of this panel");
        select(chartSpec && tabs.chart ? "chart" : "table");
        toast(`Query returned ${result.row_count} rows`);
      } catch (e) {
        toast(`SQL error: ${e.message}`);
      } finally {
        runBtn.disabled = false;
      }
    });
    panes.sql = el("div", { class: "pane" }, code, el("div", { class: "sql-tools" }, runBtn,
      el("span", { class: "hint" }, "Read-only: SELECT / WITH only, validated + sandboxed")));

    // Trace
    const trace = el("div", { class: "trace" });
    (turn.steps || []).forEach((s, i) => {
      trace.append(el("div", { class: "trace-item" },
        el("div", { class: "t" }, el("strong", {}, `${i + 1}. ${s.label}`), el("span", { class: s.ok ? "" : "bad" }, s.ok ? (s.summary || "") : `failed: ${s.error || ""}`)),
        s.sql ? el("pre", { html: highlightSQL(s.sql) }) : null));
    });
    panes.trace = el("div", { class: "pane" }, trace.childNodes.length ? trace : el("div", { class: "no-chart" }, "No steps recorded"));

    order.forEach((n) => wrap.append(panes[n]));
    select(order[0]);
    return wrap;
  }

  // ------------------------------------------------------------ chat flow
  function hideEmpty() { const e = $("#emptyState"); if (e) e.style.display = "none"; }
  function scrollThread() { const v = $("#view-analyst"); v.scrollTo({ top: v.scrollHeight, behavior: "smooth" }); }

  async function ask(question) {
    question = (question || "").trim();
    if (!question || state.busy) return;
    showView("analyst");
    hideEmpty();
    state.busy = true;
    $("#sendBtn").disabled = true;
    const thread = $("#thread");
    thread.append(el("div", { class: "msg-user" }, question));
    const msg = createAssistantMessage();
    thread.append(msg.node);
    const statusRow = addStep(msg, null, "Understanding the question");
    scrollThread();

    let finalTurn = null;
    let errored = false;
    try {
      const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, conversation_id: state.conversationId }) });
      if (!res.ok || !res.body) throw new Error(`Server returned ${res.status}`);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let firstTool = true;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 1);
          if (!line) continue;
          const ev = JSON.parse(line);
          if (ev.type === "conversation") {
            const isNew = state.conversationId !== ev.id;
            state.conversationId = ev.id;
            if (isNew) loadHistory();
          } else if (ev.type === "tool_call") {
            if (firstTool) { finishStep(statusRow, true); firstTool = false; }
            addStep(msg, ev.id, ev.label);
          } else if (ev.type === "tool_result") {
            finishStep(msg.stepMap.get(ev.id), ev.ok, ev.ok ? ev.summary : "error, retrying");
          } else if (ev.type === "answer") {
            if (firstTool) finishStep(statusRow, true);
            msg.answer.classList.add("cursor");
            await typeOut(msg.answer, ev.text);
            msg.answer.classList.remove("cursor");
          } else if (ev.type === "final") {
            finalTurn = ev.turn;
          } else if (ev.type === "error") {
            errored = true;
            finishStep(statusRow, false);
            msg.answer.innerHTML = `<p class="error">${esc(ev.message)}</p>`;
          }
          scrollThread();
        }
      }
    } catch (e) {
      errored = true;
      finishStep(statusRow, false);
      msg.answer.innerHTML = `<p class="error">Something went wrong: ${esc(e.message)}</p>`;
    }
    if (finalTurn) {
      msg.answer.innerHTML = markdown(finalTurn.answer);
      collapseSteps(msg, finalTurn.steps || []);
      renderTurnExtras(msg, finalTurn);
      loadHistory();
    } else if (!errored) {
      msg.answer.innerHTML = '<p class="error">No answer was produced.</p>';
    }
    state.busy = false;
    $("#sendBtn").disabled = false;
    scrollThread();
  }

  // Reveal the answer progressively (word chunks) for a streaming feel.
  function typeOut(node, text) {
    return new Promise((resolve) => {
      const words = text.split(/(\s+)/);
      let i = 0;
      const step = () => {
        i = Math.min(words.length, i + 6);
        node.innerHTML = markdown(words.slice(0, i).join(""));
        if (i < words.length) setTimeout(step, 16); else resolve();
      };
      step();
    });
  }

  function renderStoredTurn(turn) {
    const thread = $("#thread");
    thread.append(el("div", { class: "msg-user" }, turn.question));
    const msg = createAssistantMessage();
    thread.append(msg.node);
    (turn.steps || []).forEach((s) => finishStep(addStep(msg, null, s.label), s.ok, s.summary));
    collapseSteps(msg, turn.steps || []);
    msg.answer.innerHTML = markdown(turn.answer);
    renderTurnExtras(msg, turn);
  }

  function resetThread() {
    $$("#thread > :not(#emptyState)").forEach((n) => n.remove());
    $("#emptyState").style.display = "";
  }

  async function openConversation(id) {
    try {
      const conv = await api(`/api/conversations/${id}`);
      state.conversationId = conv.id;
      resetThread();
      hideEmpty();
      conv.turns.forEach(renderStoredTurn);
      showView("analyst");
      loadHistory();
      scrollThread();
    } catch (e) { toast(e.message); }
  }

  function newChat() {
    state.conversationId = null;
    resetThread();
    showView("analyst");
    loadHistory();
  }

  // ------------------------------------------------------------ sidebar history
  async function loadHistory() {
    const list = $("#historyList");
    let convs = [];
    try { convs = await api("/api/conversations"); } catch (_) { /* ignore */ }
    list.innerHTML = "";
    if (!convs.length) { list.append(el("li", { class: "none" }, "No chats yet")); return; }
    convs.forEach((c) => {
      const del = el("button", { class: "del", title: "Delete chat", "aria-label": "Delete chat", html: ICONS.trash });
      del.addEventListener("click", async (e) => {
        e.stopPropagation();
        await api(`/api/conversations/${c.id}`, { method: "DELETE" });
        if (state.conversationId === c.id) newChat(); else loadHistory();
        toast("Chat deleted");
      });
      list.append(el("li", { class: c.id === state.conversationId ? "active" : "", onclick: () => openConversation(c.id), title: c.title },
        el("span", { class: "t" }, c.title), del));
    });
  }

  // ------------------------------------------------------------ data dictionary
  let schemaLoaded = false;
  async function loadSchema() {
    if (schemaLoaded) return;
    const wrap = $("#schema");
    try {
      const tables = await api("/api/schema");
      wrap.innerHTML = "";
      tables.sort((a, b) => (a.name === "monthly_kpis" ? -1 : b.name === "monthly_kpis" ? 1 : a.name === "sales" ? -1 : b.name === "sales" ? 1 : 0));
      tables.forEach((t) => {
        const cols = el("div", { class: "cols" }, ...t.columns.map((c) =>
          el("div", {}, el("code", {}, c.name), el("span", { class: "ty" }, c.type || "—"), el("span", { class: "d" }, c.description || ""))));
        wrap.append(el("div", { class: "card" },
          el("h3", {}, el("code", {}, t.name), el("span", { class: "kind" }, t.type), el("span", { class: "rows" }, `${t.rows.toLocaleString()} rows`)),
          el("p", { class: "desc" }, t.description || ""), cols));
      });
      schemaLoaded = true;
    } catch (e) { wrap.textContent = `Could not load schema: ${e.message}`; }
  }

  // ------------------------------------------------------------ boot
  async function boot() {
    initTheme();
    $$(".nav-item").forEach((n) => n.addEventListener("click", () => showView(n.dataset.view)));
    $("#menuBtn").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
    $("#newChatBtn").addEventListener("click", newChat);
    $$("[data-ask]").forEach((b) => b.addEventListener("click", () => ask(b.dataset.ask)));
    $("#heroForm").addEventListener("submit", (e) => { e.preventDefault(); const v = $("#heroInput").value; $("#heroInput").value = ""; ask(v); });
    const input = $("#input");
    const autosize = () => { input.style.height = "auto"; input.style.height = Math.min(160, input.scrollHeight) + "px"; };
    input.addEventListener("input", autosize);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#composer").requestSubmit(); }
    });
    $("#composer").addEventListener("submit", (e) => { e.preventDefault(); const v = input.value; input.value = ""; autosize(); ask(v); });
    state.renderers.push(() => { if (state.dashboard) renderOverview(); });

    try {
      state.health = await api("/api/health");
      const pill = $("#modePill");
      pill.classList.add(state.health.mode);
      $("#modeText").textContent = state.health.mode === "claude" ? `Claude · ${state.health.model}` : "Offline demo mode";
      pill.title = state.health.mode === "claude" ? "Answers are generated by Claude with tool use"
        : "No API key configured: a built-in SQL engine answers common KPI questions";
      const [a, b] = state.health.data_range;
      $("#rangePill").textContent = `Data: ${monthLabel(a, true)} – ${monthLabel(b, true)}`;
    } catch (e) {
      $("#modeText").textContent = "API unavailable";
    }
    api("/api/suggestions").then((items) => {
      $("#suggestions").replaceChildren(...items.slice(0, 8).map((s) =>
        el("button", { class: "suggestion", onclick: () => ask(s.question) }, el("span", { class: "cat" }, s.category), el("span", { class: "q" }, s.question))));
    }).catch(() => {});
    loadOverview();
    loadHistory();
    const params = new URLSearchParams(location.search);
    if (params.get("view")) showView(params.get("view"));
    if (params.get("q")) ask(params.get("q"));
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
