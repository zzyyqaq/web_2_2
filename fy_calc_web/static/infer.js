async function fetchJSON(url, opts) {
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
    throw new Error("auth required");
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json();
}

const INFER_STATE_KEY = "fy_infer_state_v1";

function readInferState() {
  try {
    const raw = localStorage.getItem(INFER_STATE_KEY);
    if (!raw) return {};
    const obj = JSON.parse(raw);
    return obj && typeof obj === "object" ? obj : {};
  } catch (_) {
    return {};
  }
}

function writeInferState(next) {
  try {
    localStorage.setItem(INFER_STATE_KEY, JSON.stringify(next || {}));
  } catch (_) {}
}

function merge(a, b) {
  return Object.assign({}, a || {}, b || {});
}

function getQueryState() {
  try {
    const qs = new URLSearchParams(window.location.search || "");
    const out = {};
    if (qs.has("model")) out.model = qs.get("model") || "";
    if (qs.has("csv")) out.csv = qs.get("csv") || "";
    if (qs.has("previewN")) out.previewN = qs.get("previewN") || "";
    if (qs.has("offset")) out.offset = qs.get("offset") || "";
    if (qs.has("page")) out.page = qs.get("page") || "";
    return out;
  } catch (_) {
    return {};
  }
}

function setQueryState(state) {
  try {
    const qs = new URLSearchParams(window.location.search || "");
    function put(k, v) {
      const s = v == null ? "" : String(v);
      if (!s) qs.delete(k);
      else qs.set(k, s);
    }
    put("model", state.model || "");
    put("csv", state.csv || "");
    put("previewN", state.previewN || "");
    put("offset", state.offset || "");
    put("page", state.page || "");
    const next = qs.toString();
    const url = next ? `${window.location.pathname}?${next}` : window.location.pathname;
    window.history.replaceState({}, "", url);
  } catch (_) {}
}

function fmt(v) {
  if (v === null || v === undefined) return "null";
  if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(6).replace(/\.?0+$/, "") : "NaN";
  return String(v);
}

function setStats(stats) {
  const items = [
    ["总行数", stats.count_total],
    ["有效样本", stats.count_valid],
    ["RMSE", stats.rmse],
    ["MAE", stats.mae],
    ["Mean Error", stats.mean_error],
  ];
  if (Array.isArray(stats.rmse_by_step)) {
    items.push(["RMSE(step1-5)", stats.rmse_by_step.map((x) => fmt(x)).join(", ")]);
  }
  if (Array.isArray(stats.mae_by_step)) {
    items.push(["MAE(step1-5)", stats.mae_by_step.map((x) => fmt(x)).join(", ")]);
  }
  const root = document.getElementById("stats");
  root.innerHTML = "";
  for (const [k, v] of items) {
    const div = document.createElement("div");
    div.className = "stat";
    div.innerHTML = `<div class="k">${k}</div><div class="v">${fmt(v)}</div>`;
    root.appendChild(div);
  }
}

function setPreview(columns, rows) {
  const theadRow = document.querySelector("#previewTable thead tr");
  theadRow.innerHTML = "";
  for (const col of columns) {
    const th = document.createElement("th");
    th.textContent = col;
    theadRow.appendChild(th);
  }

  const tbody = document.querySelector("#previewTable tbody");
  tbody.innerHTML = "";
  for (const row of rows) {
    const tr = document.createElement("tr");
    for (const col of columns) {
      const td = document.createElement("td");
      td.textContent = fmt(row[col]);
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
}

function prepareChartCanvas(canvas) {
  if (!canvas) return null;
  const cssWidth = (canvas.parentElement && canvas.parentElement.clientWidth) || canvas.clientWidth || 0;
  const rect = canvas.getBoundingClientRect();
  const cssHeight = Math.round(rect.height || 0);
  if (cssWidth <= 0 || cssHeight <= 0) return null;

  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.floor(cssWidth * dpr));
  const h = Math.max(1, Math.floor(cssHeight * dpr));
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;

  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssWidth, cssHeight);
  return { ctx, W: cssWidth, H: cssHeight };
}

function drawChart(rows) {
  const canvas = document.getElementById("chart");
  const prepared = prepareChartCanvas(canvas);
  if (!prepared) return;
  const { ctx, W, H } = prepared;

  // 支持两种输出：raw(truth/pred) 与 trend(True_Trend/Pred_Trend)
  const hasRaw = rows.length && Object.prototype.hasOwnProperty.call(rows[0], "true_value");
  const yTrue = rows.map((r) =>
    typeof (hasRaw ? r.true_value : r.True_Trend) === "number" ? (hasRaw ? r.true_value : r.True_Trend) : null
  );
  const yPred = rows.map((r) =>
    typeof (hasRaw ? r.predicted_value : r.Pred_Trend) === "number" ? (hasRaw ? r.predicted_value : r.Pred_Trend) : null
  );

  const xKey = hasRaw ? "timestamp" : "Date";
  const xLabels = rows.map((r, i) => String((hasRaw ? r.timestamp : r.Date) ?? i));

  const finite = [];
  for (const v of [...yTrue, ...yPred]) {
    if (typeof v === "number" && Number.isFinite(v)) finite.push(v);
  }
  if (!finite.length) return;

  let yMinRaw = Math.min(...finite);
  let yMaxRaw = Math.max(...finite);
  const span = yMaxRaw - yMinRaw || 1;
  const pad = 0.12 * span;
  let yMin = yMinRaw - pad;
  let yMax = yMaxRaw + pad;

  function niceStep(rawStep) {
    const p = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const f = rawStep / p;
    let nf = 1;
    if (f <= 1) nf = 1;
    else if (f <= 2) nf = 2;
    else if (f <= 5) nf = 5;
    else nf = 10;
    return nf * p;
  }

  function buildTicks(minV, maxV, approxCount) {
    const step = niceStep((maxV - minV) / Math.max(2, approxCount));
    const start = Math.floor(minV / step) * step;
    const end = Math.ceil(maxV / step) * step;
    const ticks = [];
    for (let v = start; v <= end + step * 0.5; v += step) ticks.push(v);
    return { ticks, start, end };
  }

  const { ticks: yTicks, start: yTickMin, end: yTickMax } = buildTicks(yMin, yMax, 5);
  yMin = yTickMin;
  yMax = yTickMax;

  const left = 70;
  const right = 16;
  const top = 14;
  const bottom = 52;

  const plotW = W - left - right;
  const plotH = H - top - bottom;

  function x(i) {
    if (rows.length <= 1) return left;
    return left + (i * plotW) / (rows.length - 1);
  }
  function y(v) {
    return top + ((yMax - v) * plotH) / (yMax - yMin);
  }

  ctx.save();
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.font = "12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";

  // grid + y ticks
  ctx.strokeStyle = "rgba(159,178,200,0.25)";
  ctx.fillStyle = "rgba(84, 102, 129, 0.85)";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (const tv of yTicks) {
    const py = y(tv);
    ctx.beginPath();
    ctx.moveTo(left, py);
    ctx.lineTo(left + plotW, py);
    ctx.stroke();
    ctx.fillText(fmt(tv), left - 8, py);
  }

  // x ticks
  const xTickCount = Math.min(6, Math.max(2, rows.length));
  const xIdxs = [];
  for (let k = 0; k < xTickCount; k++) {
    const idx = Math.round((k * (rows.length - 1)) / (xTickCount - 1));
    xIdxs.push(idx);
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (const idx of xIdxs) {
    const px = x(idx);
    ctx.beginPath();
    ctx.moveTo(px, top);
    ctx.lineTo(px, top + plotH);
    ctx.stroke();
    const label = xLabels[idx] || "";
    const show = label.length > 12 ? `${label.slice(0, 5)}…${label.slice(-5)}` : label;
    ctx.fillText(show, px, top + plotH + 10);
  }

  // axes
  ctx.strokeStyle = "rgba(120, 140, 170, 0.9)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(left, top);
  ctx.lineTo(left, top + plotH);
  ctx.lineTo(left + plotW, top + plotH);
  ctx.stroke();

  // axis labels
  ctx.fillStyle = "rgba(56, 70, 92, 0.95)";
  ctx.textAlign = "center";
  ctx.textBaseline = "bottom";
  ctx.fillText(xKey, left + plotW / 2, H - 8);
  ctx.save();
  ctx.translate(16, top + plotH / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.fillText(hasRaw ? "Value" : "Trend", 0, 0);
  ctx.restore();

  function drawLine(series, color, width) {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < series.length; i++) {
      const v = series[i];
      if (typeof v !== "number" || !Number.isFinite(v)) continue;
      const px = x(i);
      const py = y(v);
      if (!started) {
        ctx.moveTo(px, py);
        started = true;
      } else {
        ctx.lineTo(px, py);
      }
    }
    ctx.stroke();
  }

  drawLine(yTrue, "rgba(60,140,255,0.95)", 1.6);
  drawLine(yPred, "rgba(255,180,0,0.95)", 1.2);

  // legend
  const legend = [
    { name: "True", color: "rgba(60,140,255,0.95)" },
    { name: "Pred", color: "rgba(255,180,0,0.95)" },
  ];
  let lx = left + 10;
  const ly = top + 10;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  for (const it of legend) {
    ctx.strokeStyle = it.color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(lx, ly);
    ctx.lineTo(lx + 18, ly);
    ctx.stroke();
    ctx.fillStyle = "rgba(56, 70, 92, 0.95)";
    ctx.fillText(it.name, lx + 24, ly);
    lx += 24 + ctx.measureText(it.name).width + 18;
  }

  ctx.restore();
}

async function main() {
  const modelSelect = document.getElementById("modelSelect");
  const csvSelect = document.getElementById("csvSelect");
  const fileInput = document.getElementById("fileInput");
  const colInput = document.getElementById("colInput");
  const btnRun = document.getElementById("btnRun");
  const btnDownload = document.getElementById("btnDownload");
  const alarmBox = document.getElementById("alarmBox");
  const refPointsBox = document.getElementById("refPointsBox");
  const refPanelBox = document.getElementById("refPanelBox");
  const btnOpenAlarms = document.getElementById("btnOpenAlarms");
  const btnDownloadAlarm = document.getElementById("btnDownloadAlarm");
  const inferAlarmBar = document.getElementById("inferAlarmBar");
  const inferAlarmBarTitle = document.getElementById("inferAlarmBarTitle");
  const inferAlarmBarText = document.getElementById("inferAlarmBarText");
  const btnInferAlarmBarClose = document.getElementById("btnInferAlarmBarClose");
  const btnInferAlarmBarOpen = document.getElementById("btnInferAlarmBarOpen");
  const btnInferAlarmBarDownload = document.getElementById("btnInferAlarmBarDownload");
  const previewNInput = document.getElementById("previewN");
  const offsetInput = document.getElementById("offset");
  const pageInput = document.getElementById("page");
  const pageTotalInput = document.getElementById("pageTotal");
  const btnPrevPage = document.getElementById("btnPrevPage");
  const btnNextPage = document.getElementById("btnNextPage");

  // collapsible panels
  const btnInferInputToggle = document.getElementById("btnInferInputToggle");
  const inferInputBody = document.getElementById("inferInputBody");
  const btnInferStatsToggle = document.getElementById("btnInferStatsToggle");
  const inferStatsBody = document.getElementById("inferStatsBody");
  const btnInferAlarmToggle = document.getElementById("btnInferAlarmToggle");
  const inferAlarmBody = document.getElementById("inferAlarmBody");
  const btnInferChartToggle = document.getElementById("btnInferChartToggle");
  const inferChartBody = document.getElementById("inferChartBody");
  const btnInferPreviewToggle = document.getElementById("btnInferPreviewToggle");
  const inferPreviewBody = document.getElementById("inferPreviewBody");
  const PAGE_SIZE = 20;

  let lastDownloadName = null;
  let lastTotal = 0;
  let modelsById = {};
  let lastChartRows = null;
  let lastAlarmReportId = null;

  function persistFormState() {
    const s = readInferState();
    const next = merge(s, {
      model: (modelSelect && modelSelect.value) || "",
      csv: (csvSelect && csvSelect.value) || "",
      previewN: (previewNInput && previewNInput.value) || "",
      offset: (offsetInput && offsetInput.value) || "",
      page: (pageInput && pageInput.value) || "",
      scrollY: window.scrollY || 0,
      updatedAt: Date.now(),
    });
    writeInferState(next);
    setQueryState(next);
    return next;
  }

  function setRefPoints(refPoints) {
    if (!refPointsBox) return;
    const pts = Array.isArray(refPoints) ? refPoints.map((x) => String(x || "").trim()).filter(Boolean) : [];
    if (!pts.length) {
      refPointsBox.textContent = "";
      refPointsBox.style.display = "none";
      return;
    }
    refPointsBox.textContent = `参考点(列名)：${pts.join(", ")}`;
    refPointsBox.style.display = "block";
  }

  function clearNode(el) {
    if (!el) return;
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function makeBadge(text, cls) {
    const span = document.createElement("span");
    span.className = `ref-badge ${cls || ""}`.trim();
    span.textContent = String(text || "");
    return span;
  }

  function makeSparkline(values, lsl, usl) {
    const w = 140;
    const h = 32;
    const pad = 2;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "ref-spark");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

    const pts = Array.isArray(values) ? values : [];
    const nums = pts
      .map((v) => (typeof v === "number" ? v : Number(v)))
      .map((v) => (Number.isFinite(v) ? v : null));
    const finite = nums.filter((v) => v != null);
    if (finite.length < 2) return svg;
    const lo0 = Math.min(...finite);
    const hi0 = Math.max(...finite);
    const lslN = typeof lsl === "number" ? lsl : Number(lsl);
    const uslN = typeof usl === "number" ? usl : Number(usl);
    const haveSpec = Number.isFinite(lslN) && Number.isFinite(uslN);
    const lo = haveSpec ? Math.min(lo0, lslN, uslN) : lo0;
    const hi = haveSpec ? Math.max(hi0, lslN, uslN) : hi0;
    const span = hi - lo || 1;
    const n = Math.max(1, nums.length);

    if (haveSpec) {
      const yLsl = h - pad - ((lslN - lo) / span) * (h - pad * 2);
      const yUsl = h - pad - ((uslN - lo) / span) * (h - pad * 2);
      const l1 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      l1.setAttribute("x1", String(pad));
      l1.setAttribute("x2", String(w - pad));
      l1.setAttribute("y1", String(yLsl));
      l1.setAttribute("y2", String(yLsl));
      l1.setAttribute("stroke", "rgba(239, 68, 68, 0.75)");
      l1.setAttribute("stroke-width", "1");
      svg.appendChild(l1);
      const l2 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      l2.setAttribute("x1", String(pad));
      l2.setAttribute("x2", String(w - pad));
      l2.setAttribute("y1", String(yUsl));
      l2.setAttribute("y2", String(yUsl));
      l2.setAttribute("stroke", "rgba(239, 68, 68, 0.75)");
      l2.setAttribute("stroke-width", "1");
      svg.appendChild(l2);
    }

    const points = [];
    for (let i = 0; i < nums.length; i++) {
      const v = nums[i];
      if (v == null) continue;
      const x = nums.length === 1 ? pad : pad + (i / (n - 1)) * (w - pad * 2);
      const y = h - pad - ((v - lo) / span) * (h - pad * 2);
      points.push(`${x.toFixed(2)},${y.toFixed(2)}`);
    }
    const pl = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    pl.setAttribute("points", points.join(" "));
    pl.setAttribute("fill", "none");
    pl.setAttribute("stroke", "rgba(22, 119, 255, 0.95)");
    pl.setAttribute("stroke-width", "2");
    pl.setAttribute("stroke-linecap", "round");
    pl.setAttribute("stroke-linejoin", "round");
    svg.appendChild(pl);
    return svg;
  }

  function makeDetailChart(rows, lsl, usl) {
    const w = 720;
    const h = 140;
    const padL = 44;
    const padR = 10;
    const padT = 10;
    const padB = 26;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "ref-chart");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.style.width = "100%";
    svg.style.height = "120px";

    const rs = Array.isArray(rows) ? rows : [];
    const vals = rs.map((r) => (typeof r.value === "number" ? r.value : Number(r.value))).map((v) => (Number.isFinite(v) ? v : null));
    const finite = vals.filter((v) => v != null);
    if (finite.length < 2) return svg;
    const lslN = typeof lsl === "number" ? lsl : Number(lsl);
    const uslN = typeof usl === "number" ? usl : Number(usl);
    const haveSpec = Number.isFinite(lslN) && Number.isFinite(uslN);
    const lo0 = Math.min(...finite);
    const hi0 = Math.max(...finite);
    const lo = haveSpec ? Math.min(lo0, lslN, uslN) : lo0;
    const hi = haveSpec ? Math.max(hi0, lslN, uslN) : hi0;
    const span = hi - lo || 1;

    const x0 = padL;
    const x1 = w - padR;
    const y0 = h - padB;
    const y1 = padT;

    const axis = document.createElementNS("http://www.w3.org/2000/svg", "path");
    axis.setAttribute("d", `M ${x0} ${y1} V ${y0} H ${x1}`);
    axis.setAttribute("fill", "none");
    axis.setAttribute("stroke", "rgba(93, 106, 128, 0.55)");
    axis.setAttribute("stroke-width", "1");
    svg.appendChild(axis);

    function yMap(v) {
      return y0 - ((v - lo) / span) * (y0 - y1);
    }

    if (haveSpec) {
      for (const [name, v] of [["LSL", lslN], ["USL", uslN]]) {
        const yy = yMap(v);
        const ln = document.createElementNS("http://www.w3.org/2000/svg", "line");
        ln.setAttribute("x1", String(x0));
        ln.setAttribute("x2", String(x1));
        ln.setAttribute("y1", String(yy));
        ln.setAttribute("y2", String(yy));
        ln.setAttribute("stroke", "rgba(239, 68, 68, 0.75)");
        ln.setAttribute("stroke-width", "1");
        ln.setAttribute("stroke-dasharray", "4 3");
        svg.appendChild(ln);
        const t = document.createElementNS("http://www.w3.org/2000/svg", "text");
        t.setAttribute("x", String(x1 - 2));
        t.setAttribute("y", String(yy - 2));
        t.setAttribute("text-anchor", "end");
        t.setAttribute("font-size", "10");
        t.setAttribute("fill", "rgba(239, 68, 68, 0.9)");
        t.textContent = `${name}=${fmt(v)}`;
        svg.appendChild(t);
      }
    }

    // y labels (min/max)
    for (const [yy, label] of [[yMap(hi), fmt(hi)], [yMap(lo), fmt(lo)]]) {
      const t = document.createElementNS("http://www.w3.org/2000/svg", "text");
      t.setAttribute("x", String(x0 - 6));
      t.setAttribute("y", String(yy));
      t.setAttribute("text-anchor", "end");
      t.setAttribute("dominant-baseline", "middle");
      t.setAttribute("font-size", "10");
      t.setAttribute("fill", "rgba(93, 106, 128, 0.85)");
      t.textContent = String(label || "");
      svg.appendChild(t);
    }

    const n = vals.length;
    const points = [];
    for (let i = 0; i < n; i++) {
      const v = vals[i];
      if (v == null) continue;
      const x = n === 1 ? x0 : x0 + (i / (n - 1)) * (x1 - x0);
      const y = yMap(v);
      points.push(`${x.toFixed(2)},${y.toFixed(2)}`);
    }
    const pl = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    pl.setAttribute("points", points.join(" "));
    pl.setAttribute("fill", "none");
    pl.setAttribute("stroke", "rgba(22, 119, 255, 0.95)");
    pl.setAttribute("stroke-width", "2");
    pl.setAttribute("stroke-linecap", "round");
    pl.setAttribute("stroke-linejoin", "round");
    svg.appendChild(pl);

    // x labels (first/last timestamp)
    const firstTs = rs[0] && rs[0].timestamp ? String(rs[0].timestamp) : "";
    const lastTs = rs[n - 1] && rs[n - 1].timestamp ? String(rs[n - 1].timestamp) : "";
    const xl = document.createElementNS("http://www.w3.org/2000/svg", "text");
    xl.setAttribute("x", String(x0));
    xl.setAttribute("y", String(h - 8));
    xl.setAttribute("text-anchor", "start");
    xl.setAttribute("font-size", "10");
    xl.setAttribute("fill", "rgba(93, 106, 128, 0.85)");
    xl.textContent = firstTs ? firstTs.slice(0, 19) : "t0";
    svg.appendChild(xl);
    const xr = document.createElementNS("http://www.w3.org/2000/svg", "text");
    xr.setAttribute("x", String(x1));
    xr.setAttribute("y", String(h - 8));
    xr.setAttribute("text-anchor", "end");
    xr.setAttribute("font-size", "10");
    xr.setAttribute("fill", "rgba(93, 106, 128, 0.85)");
    xr.textContent = lastTs ? lastTs.slice(0, 19) : `t${n - 1}`;
    svg.appendChild(xr);

    return svg;
  }

  function renderRefPanel(panel) {
    if (!refPanelBox) return;
    clearNode(refPanelBox);
    if (!panel || !panel.groups || !Array.isArray(panel.groups) || panel.groups.length === 0) {
      refPanelBox.style.display = "none";
      return;
    }
    refPanelBox.style.display = "block";

    const title = document.createElement("div");
    title.className = "ref-panel-title";
    const k = Number(panel.k || 20);
    const asOf = panel.asOf || {};
    const asOfParts = [
      asOf.pvi ? `PVI=${String(asOf.pvi)}` : null,
      asOf.timestamp ? `t=${String(asOf.timestamp)}` : null,
    ].filter(Boolean);
    title.textContent = `参考点面板（最近${Number.isFinite(k) ? k : 20}条实测）${asOfParts.length ? " | " + asOfParts.join(" ") : ""}`;
    refPanelBox.appendChild(title);

    for (const g of panel.groups || []) {
      const feat = String(g.feature || "").trim();
      if (feat) {
        const gh = document.createElement("div");
        gh.className = "ref-group-title";
        gh.textContent = `目标列：${feat}`;
        refPanelBox.appendChild(gh);
      }

      for (const r of g.refs || []) {
        const details = document.createElement("details");
        details.className = "ref-detail";
        const summary = document.createElement("summary");

        const col = document.createElement("span");
        col.className = "ref-summary-col code";
        col.textContent = String(r.col || "");
        summary.appendChild(col);

        const metrics = document.createElement("div");
        metrics.className = "ref-summary-metrics";

        if (r.missing) {
          metrics.appendChild(makeBadge("列缺失", "oos"));
        } else {
          if (r.oos === true) metrics.appendChild(makeBadge("OOS", "oos"));
          else if (r.oos === false) metrics.appendChild(makeBadge("OK", "ok"));
          else metrics.appendChild(makeBadge("OOS=?", ""));
          metrics.appendChild(makeBadge(`min=${fmt(r.min_k)}`, ""));
          metrics.appendChild(makeBadge(`max=${fmt(r.max_k)}`, ""));
        }

        summary.appendChild(metrics);
        summary.appendChild(makeSparkline(r.spark || [], r.lsl, r.usl));
        details.appendChild(summary);

        const body = document.createElement("div");
        body.className = "ref-detail-body";

        if (r.missing) {
          const p = document.createElement("div");
          p.className = "hint";
          p.textContent = "该参考点列不在当前数据中。";
          body.appendChild(p);
        } else {
          body.appendChild(makeDetailChart(r.rows || [], r.lsl, r.usl));
          const wrap = document.createElement("div");
          wrap.className = "table-wrap";
          const table = document.createElement("table");
          const thead = document.createElement("thead");
          const trh = document.createElement("tr");
          for (const h of ["PVI", "timestamp", "value", "是否超差"]) {
            const th = document.createElement("th");
            th.textContent = h;
            trh.appendChild(th);
          }
          thead.appendChild(trh);
          table.appendChild(thead);
          const tbody = document.createElement("tbody");
          for (const row of r.rows || []) {
            const tr = document.createElement("tr");
            const oosText = row.oos === true ? "是" : row.oos === false ? "否" : "";
            const cols = [
              row.pvi || "",
              row.timestamp || "",
              fmt(row.value),
              oosText,
            ];
            for (const c of cols) {
              const td = document.createElement("td");
              td.textContent = String(c || "");
              tr.appendChild(td);
            }
            tbody.appendChild(tr);
          }
          table.appendChild(tbody);
          wrap.appendChild(table);
          body.appendChild(wrap);
        }

        details.appendChild(body);
        refPanelBox.appendChild(details);
      }
    }
  }

  function clearRunState() {
    lastDownloadName = null;
    lastTotal = 0;
    lastChartRows = null;
    if (btnDownload) {
      btnDownload.disabled = true;
      btnDownload.onclick = null;
    }
    if (btnPrevPage) btnPrevPage.disabled = true;
    if (btnNextPage) btnNextPage.disabled = true;
    setRefPoints([]);
    renderRefPanel(null);

    const s = readInferState();
    const next = merge(s, {
      downloadName: null,
      stats: null,
      alarm: null,
      ref_points: null,
      ref_panel: null,
      lastTotal: 0,
      lastRun: null,
    });
    writeInferState(next);
  }

function setAlarmBanner(kind, lines) {
  if (!alarmBox) return;
  const k = String(kind || "info");
  alarmBox.className = `alert ${k}`;
  let msg = Array.isArray(lines) ? lines.filter(Boolean).join("\n") : String(lines || "");
  // Mode A: hide confusion-related display (TP/FP/FN/TN/MISS) on the infer page.
  msg = msg.replace(/\s*\|\s*[^|]*MISS[^|]*/g, "");
  alarmBox.textContent = msg;
}

  function hideInferAlarmBar() {
    if (!inferAlarmBar) return;
    inferAlarmBar.style.display = "none";
    if (inferAlarmBarText) inferAlarmBarText.textContent = "";
    if (inferAlarmBarTitle) inferAlarmBarTitle.textContent = "超限预警";
    lastAlarmReportId = null;
    if (btnInferAlarmBarDownload) btnInferAlarmBarDownload.disabled = true;
  }

  function showInferAlarmBar({ title, lines, reportId }) {
    if (!inferAlarmBar) return;
    inferAlarmBar.style.display = "block";
    if (inferAlarmBarTitle) inferAlarmBarTitle.textContent = title || "超限预警";
    if (inferAlarmBarText) {
      let msg = Array.isArray(lines) ? lines.filter(Boolean).join("\n") : String(lines || "");
      // Mode A: hide confusion-related display (TP/FP/FN/TN/MISS) on the infer page.
      msg = msg.replace(/\s*\|\s*[^|]*MISS[^|]*/g, "");
      inferAlarmBarText.textContent = msg;
    }

    const id = reportId == null ? null : Number(reportId);
    lastAlarmReportId = Number.isFinite(id) ? id : null;

    if (btnInferAlarmBarOpen) {
      btnInferAlarmBarOpen.disabled = !lastAlarmReportId;
      btnInferAlarmBarOpen.onclick = () => {
        if (!lastAlarmReportId) {
          window.location.href = "/alarms";
          return;
        }
        window.location.href = `/alarms?report=${encodeURIComponent(String(lastAlarmReportId))}`;
      };
    }
    if (btnInferAlarmBarDownload) {
      btnInferAlarmBarDownload.disabled = !lastAlarmReportId;
      btnInferAlarmBarDownload.onclick = () => {
        if (!lastAlarmReportId) return;
        window.location.href = `/api/alarms/${lastAlarmReportId}/download`;
      };
    }
  }

  function suggestForAlarmError(err) {
    const raw = String(err || "").trim();
    const msg = raw.toLowerCase();
    const tips = [];
    if (!raw) return tips;
    if (msg.includes("readonly database") || msg.includes("attempt to write a readonly database")) {
      tips.push("建议检查：`fy_calc_web/fy_calc.db` 是否有写权限，或用环境变量 `FY_DB_PATH` 指到可写路径。");
    }
    if (msg.includes("permission denied") || msg.includes("access is denied")) {
      tips.push("建议检查：`uploads/`、`uploads/alarms/` 目录是否可写；Windows 下确认目录权限与杀毒/占用。");
    }
    if (msg.includes("no multistep prediction columns")) {
      tips.push("建议检查：模型输出列是否完整（pred_step2.. 等），以及当前模型是否为 5-step。");
    }
    return tips;
  }

  function setupCollapsed(btn, body, storageKey, onExpand) {
    if (!btn || !body) return;

    function setCollapsed(collapsed) {
      body.style.display = collapsed ? "none" : "";
      btn.textContent = collapsed ? "\u25b8" : "\u25be";
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      try {
        localStorage.setItem(storageKey, collapsed ? "1" : "0");
      } catch (_) {}
      if (!collapsed && typeof onExpand === "function") {
        onExpand();
      }
    }

    let collapsed = false;
    try {
      collapsed = localStorage.getItem(storageKey) === "1";
    } catch (_) {}
    setCollapsed(collapsed);
    btn.addEventListener("click", () => {
      const isCollapsed = body.style.display === "none";
      setCollapsed(!isCollapsed);
    });
  }

  setupCollapsed(btnInferInputToggle, inferInputBody, "fy_infer_input_collapsed");
  setupCollapsed(btnInferStatsToggle, inferStatsBody, "fy_infer_stats_collapsed");
  setupCollapsed(btnInferAlarmToggle, inferAlarmBody, "fy_infer_alarm_collapsed");
  setupCollapsed(btnInferChartToggle, inferChartBody, "fy_infer_chart_collapsed", () => {
    if (lastChartRows && Array.isArray(lastChartRows)) drawChart(lastChartRows);
  });
  setupCollapsed(btnInferPreviewToggle, inferPreviewBody, "fy_infer_preview_collapsed");

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    if (!lastChartRows || !Array.isArray(lastChartRows)) return;
    if (inferChartBody && inferChartBody.style.display === "none") return;
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawChart(lastChartRows);
    }, 120);
  });

  async function loadModels() {
    const data = await fetchJSON("/api/infer/models");
    modelSelect.innerHTML = "";
    modelsById = {};
    for (const m of data.models || []) {
      const opt = document.createElement("option");
      opt.value = m.id;
      const horizon = m.horizon ? `, horizon=${m.horizon}` : "";
      opt.textContent = `${m.name} (lookback=${m.lookback}${horizon})`;
      if (m.available === false) opt.disabled = true;
      modelSelect.appendChild(opt);
      if (m && m.id) modelsById[m.id] = m;
    }
    // pick first available option
    const firstEnabled = Array.from(modelSelect.options).find((o) => !o.disabled);
    if (firstEnabled) modelSelect.value = firstEnabled.value;
  }

  async function loadCsvs() {
    const data = await fetchJSON("/api/csvs");
    csvSelect.innerHTML = "";
    const optEmpty = document.createElement("option");
    optEmpty.value = "";
    optEmpty.textContent = "(不选)";
    csvSelect.appendChild(optEmpty);
    for (const f of data.files || []) {
      const opt = document.createElement("option");
      opt.value = f.name;
      opt.textContent = f.name;
      csvSelect.appendChild(opt);
    }
    csvSelect.value = data.current || "";
  }

  await loadModels();
  await loadCsvs();

  // Restore persisted state (URL > localStorage)
  const saved = merge(readInferState(), getQueryState());
  if (saved.model) {
    const opt = Array.from(modelSelect.options).find((o) => o.value === saved.model && !o.disabled);
    if (opt) modelSelect.value = opt.value;
  }
  if (saved.csv != null) {
    const want = String(saved.csv || "");
    const opt = Array.from(csvSelect.options).find((o) => o.value === want);
    if (opt) csvSelect.value = want;
  }
  if (previewNInput && saved.previewN != null && String(saved.previewN || "").trim()) previewNInput.value = String(saved.previewN);
  if (offsetInput && saved.offset != null && String(saved.offset || "").trim()) offsetInput.value = String(saved.offset);
  if (pageInput && saved.page != null && String(saved.page || "").trim()) pageInput.value = String(saved.page);

  function applyModelDefaults() {
    const m = modelsById[modelSelect.value];
    if (m && m.feature) {
      colInput.value = m.feature;
    }
  }

  applyModelDefaults();
  modelSelect.addEventListener("change", () => {
    applyModelDefaults();
    clearRunState();
    persistFormState();
  });
  csvSelect.addEventListener("change", () => {
    clearRunState();
    persistFormState();
  });
  if (fileInput) {
    fileInput.addEventListener("change", () => {
      clearRunState();
      persistFormState();
    });
  }

  function currentPage() {
    const v = Number((pageInput && pageInput.value) || "1");
    return Number.isFinite(v) && v > 0 ? Math.floor(v) : 1;
  }

  function setPage(p) {
    if (!pageInput) return;
    pageInput.value = String(Math.max(1, Math.floor(p)));
  }

  function getPreviewWindow() {
    const total = Math.max(0, Number(lastTotal || 0));
    const off = Math.max(0, Math.floor(Number((offsetInput && offsetInput.value) || "0") || 0));
    const want = Math.max(1, Math.floor(Number((previewNInput && previewNInput.value) || "200") || 200));
    const avail = Math.max(0, total - off);
    const win = Math.min(want, avail);
    return { total, off, want, win };
  }

  function setPagination() {
    const { win } = getPreviewWindow();
    const totalPages = Math.max(1, Math.ceil(win / PAGE_SIZE));
    if (pageTotalInput) pageTotalInput.value = String(totalPages);
    const p = Math.min(currentPage(), totalPages);
    setPage(p);
    if (btnPrevPage) btnPrevPage.disabled = !lastDownloadName || p <= 1;
    if (btnNextPage) btnNextPage.disabled = !lastDownloadName || p >= totalPages;
  }

  async function loadPage(page) {
    if (!lastDownloadName) return;
    const p = Math.max(1, Math.floor(page || 1));
    const off0 = Math.max(0, Math.floor(Number((offsetInput && offsetInput.value) || "0") || 0));
    const offset = off0 + (p - 1) * PAGE_SIZE;
    const data = await fetchJSON(`/api/infer/page?name=${encodeURIComponent(lastDownloadName)}&offset=${offset}&n=${PAGE_SIZE}`);
    setPreview(data.columns || [], data.rows || []);
    lastChartRows = data.rows || [];
    if (!inferChartBody || inferChartBody.style.display !== "none") {
      drawChart(lastChartRows);
    }
    lastTotal = Number(data.total || 0);
    setPagination();
    const { win } = getPreviewWindow();
    const maxP = Math.max(1, Math.ceil(win / PAGE_SIZE));
    setPage(Math.min(p, maxP));
  }

  btnRun.addEventListener("click", async () => {
    btnRun.disabled = true;
    btnDownload.disabled = true;
    btnDownload.onclick = null;
    setAlarmBanner("info", "推理中…");
    setRefPoints([]);
    renderRefPanel(null);
    hideInferAlarmBar();
    if (btnOpenAlarms) btnOpenAlarms.disabled = true;
    if (btnDownloadAlarm) btnDownloadAlarm.disabled = true;
    if (btnPrevPage) btnPrevPage.disabled = true;
    if (btnNextPage) btnNextPage.disabled = true;
    lastDownloadName = null;
    try {
      const fd = new FormData();
      fd.append("model", modelSelect.value);
      fd.append("col", colInput.value.trim());
      fd.append("previewN", String(PAGE_SIZE));
      const off0 = Math.max(0, Math.floor(Number((offsetInput && offsetInput.value) || "0") || 0));
      fd.append("offset", String(off0));
      const f = fileInput.files && fileInput.files[0];
      if (f) {
        fd.append("file", f);
      } else if (csvSelect.value) {
        fd.append("csvName", csvSelect.value);
      }
 
      const res = await fetch("/api/infer/run", { method: "POST", body: fd });
      if (res.status === 401) {
        window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

      setStats(data.stats || {});
      setPreview(data.columns || [], data.rows || []);
      lastChartRows = data.rows || [];
      if (!inferChartBody || inferChartBody.style.display !== "none") {
        drawChart(lastChartRows);
      }
      setRefPoints(data.ref_points || []);
      renderRefPanel(data.ref_panel || null);

      if (alarmBox) {
        const a = data.alarm || null;
        if (a && a.reportId) {
          const nAC = Number(a.nAC ?? 0);
          const nAD = Number(a.nAD ?? 0);
          const nAE = Number(a.nAE ?? 0);
          const nBC = Number(a.nBC ?? 0);
          const nMiss = 0;
          const nAll = Number(a.nAlarm ?? nAC + nAD + nAE + nBC);
          const bannerKind = nBC > 0 ? "danger" : nAC > 0 || nAD > 0 || nAE > 0 ? "warn" : "success";
          // Legacy banner line below expects these variables.
          const nPred = nBC;
          const nJump = nAC + nAD + nAE;
          const nTrend = nAD;
          setAlarmBanner(bannerKind, [
            `预警报告已生成：${nAll}/${a.nTotal} 个关注点（超限=${nPred}，波动大(A)=${nJump}，连续变差(D)=${nTrend}，漏报=${nMiss}，LSL=${fmt(a.lsl)}，USL=${fmt(a.usl)}）`,
            `报告 #${a.reportId}`,
          ]);

          // “更像报警”：只在发生超限/漏报时弹出顶部红色条
          if (nPred > 0) {
            showInferAlarmBar({
              title: "超限预警（红灯）",
              lines: [
                `报告 #${a.reportId} | 列=${a.feature || (colInput && colInput.value) || ""} | 模型=${a.modelId || modelSelect.value}`,
                `超限(B)=${nPred} | 漏报(MISS)=${nMiss} | LSL=${fmt(a.lsl)} | USL=${fmt(a.usl)}`,
              ],
              reportId: a.reportId,
            });
          }
          if (btnOpenAlarms) {
            btnOpenAlarms.disabled = false;
            btnOpenAlarms.onclick = () => {
              window.location.href = "/alarms";
            };
          }
          if (btnDownloadAlarm) {
            btnDownloadAlarm.disabled = false;
            btnDownloadAlarm.onclick = () => {
              window.location.href = `/api/alarms/${a.reportId}/download`;
            };
          }
        } else if (a && a.missingSpec) {
          const col = a.feature || (colInput && colInput.value) || "";
          const p = a.specLimitsPath || "";
          setAlarmBanner("error", [
            "未生成预警报告：缺少规格限(LSL/USL)。",
            `列：${col}`,
            `spec_limits：${p}`,
            "建议：检查 spec_limits.csv 是否包含该列（raw_col）且 LSL/USL 为数值；或设置环境变量 `FY_SPEC_LIMITS_PATH` 指向正确文件。",
          ]);
        } else if (a && a.error) {
          setAlarmBanner("error", [
            "预警生成失败：",
            String(a.error || ""),
            ...suggestForAlarmError(a.error),
          ]);
        } else {
          setAlarmBanner("warn", [
            "未生成预警报告：当前模型/列未匹配到规格限（USL/LSL）或不支持该输出类型。",
            "建议：确认所选模型对应列、spec_limits.csv、以及模型目录可用。",
          ]);
        }
      }

      if (data.downloadName) {
        lastDownloadName = data.downloadName;
        lastTotal = (data.stats && data.stats.count_total) || 0;
        setPagination();
        setPage(1);
        btnDownload.disabled = false;
        btnDownload.onclick = () => {
          window.location.href = `/api/infer/download?name=${encodeURIComponent(data.downloadName)}`;
        };

        // persist last successful run (so returning to /infer can restore)
        const currentState = persistFormState();
          const next = merge(currentState, {
            downloadName: data.downloadName,
            lastTotal: lastTotal,
            stats: data.stats || null,
            alarm: data.alarm || null,
            ref_points: data.ref_points || [],
            ref_panel: data.ref_panel || null,
            lastRun: {
              model: modelSelect.value,
              csv: csvSelect.value,
              col: (colInput && colInput.value) || "",
            at: Date.now(),
          },
        });
        writeInferState(next);
      }
    } catch (e) {
      alert(`推理失败：${e.message}`);
    } finally {
      btnRun.disabled = false;
    }
  });

  if (btnPrevPage) {
    btnPrevPage.addEventListener("click", async () => {
      if (!lastDownloadName) return;
      try {
        btnPrevPage.disabled = true;
        await loadPage(Math.max(1, currentPage() - 1));
      } catch (e) {
        alert(`翻页失败：${e.message}`);
      } finally {
        setPagination();
      }
    });
  }
  if (btnNextPage) {
    btnNextPage.addEventListener("click", async () => {
      if (!lastDownloadName) return;
      try {
        btnNextPage.disabled = true;
        await loadPage(currentPage() + 1);
      } catch (e) {
        alert(`翻页失败：${e.message}`);
      } finally {
        setPagination();
      }
    });
  }
  if (pageInput) {
    pageInput.addEventListener("change", async () => {
      if (!lastDownloadName) return;
      try {
        await loadPage(currentPage());
        persistFormState();
      } catch (e) {
        alert(`翻页失败：${e.message}`);
      }
    });
  }

  if (previewNInput) {
    previewNInput.addEventListener("change", () => {
      if (!lastDownloadName) return;
      setPagination();
      persistFormState();
    });
  }
  if (offsetInput) {
    offsetInput.addEventListener("change", () => {
      if (!lastDownloadName) return;
      setPagination();
      persistFormState();
    });
  }

  if (btnInferAlarmBarClose) {
    btnInferAlarmBarClose.addEventListener("click", () => hideInferAlarmBar());
  }

  // Restore last run preview/stats (best-effort)
  try {
    const s = readInferState();
    if (s && s.ref_points) setRefPoints(s.ref_points);
    if (s && s.ref_panel) renderRefPanel(s.ref_panel);
    if (s && s.stats) setStats(s.stats);
    if (s && s.alarm) {
      // lightweight restore: show the alarm banner based on saved object
      const a = s.alarm || null;
      if (a && a.reportId) {
        const nAC = Number(a.nAC ?? 0);
        const nAD = Number(a.nAD ?? 0);
        const nAE = Number(a.nAE ?? 0);
        const nBC = Number(a.nBC ?? 0);
        const nMiss = 0;
        const nAll = Number(a.nAlarm ?? nAC + nAD + nAE + nBC);
        const bannerKind = nBC > 0 ? "danger" : nAC > 0 || nAD > 0 || nAE > 0 ? "warn" : "success";
        const nPred = nBC;
        const nJump = nAC + nAD + nAE;
        const nTrend = nAD;
        setAlarmBanner(bannerKind, [
          `预警报告已生成：${nAll}/${a.nTotal} 个关注点（超限=${nPred}，波动大(A)=${nJump}，连续变差(D)=${nTrend}，漏报=${nMiss}，LSL=${fmt(a.lsl)}，USL=${fmt(a.usl)}）`,
          `报告 #${a.reportId}`,
        ]);
        if (nPred > 0) {
          showInferAlarmBar({
            title: "超限预警（红灯）",
            lines: [
              `报告 #${a.reportId} | 列=${a.feature || (colInput && colInput.value) || ""} | 模型=${a.modelId || (s.lastRun && s.lastRun.model) || modelSelect.value}`,
              `超限(B)=${nPred} | 漏报(MISS)=${nMiss} | LSL=${fmt(a.lsl)} | USL=${fmt(a.usl)}`,
            ],
            reportId: a.reportId,
          });
        }
        if (btnOpenAlarms) btnOpenAlarms.disabled = false;
        if (btnDownloadAlarm) btnDownloadAlarm.disabled = false;
      }
    }
    if (s && s.downloadName) {
      lastDownloadName = String(s.downloadName);
      lastTotal = Number(s.lastTotal || 0);
      setPagination();
      if (btnDownload) {
        btnDownload.disabled = false;
        btnDownload.onclick = () => {
          window.location.href = `/api/infer/download?name=${encodeURIComponent(lastDownloadName)}`;
        };
      }
      // load current page (will also redraw chart)
      await loadPage(currentPage());
    }
    // restore scroll position
    if (s && typeof s.scrollY === "number" && Number.isFinite(s.scrollY)) {
      window.scrollTo(0, Math.max(0, Math.floor(s.scrollY)));
    }
  } catch (_) {}

  // persist current state once after init
  persistFormState();
}

main().catch((e) => alert(`初始化失败：${e.message}`));
