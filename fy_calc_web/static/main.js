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

function fmt(v) {
  if (v === null || v === undefined) return "null";
  if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(6).replace(/\.?0+$/, "") : "NaN";
  return String(v);
}

function setStats(stats) {
  const items = [
    ["总行数", stats.count_total],
    ["有效值", stats.count_non_null],
    ["缺失值", stats.count_null],
    ["均值", stats.mean],
    ["标准差", stats.std],
    ["最小值", stats.min],
    ["最大值", stats.max],
    ["Range", stats.range],
    ["控制线(±)", stats.limit],
    ["通过率", stats.pass_rate],
    ["超限数", stats.violations],
  ];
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

function rollingMean(values, windowSize) {
  const out = new Array(values.length).fill(null);
  let sum = 0;
  let count = 0;
  const q = [];
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    q.push(v);
    if (typeof v === "number" && Number.isFinite(v)) {
      sum += v;
      count += 1;
    }
    if (q.length > windowSize) {
      const old = q.shift();
      if (typeof old === "number" && Number.isFinite(old)) {
        sum -= old;
        count -= 1;
      }
    }
    if (q.length === windowSize && count > 0) out[i] = sum / count;
  }
  return out;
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

function drawChart(rows, limit) {
  const canvas = document.getElementById("chart");
  const prepared = prepareChartCanvas(canvas);
  if (!prepared) return;
  const { ctx, W, H } = prepared;

  const values = rows.map((r) => (typeof r.Result === "number" ? r.Result : null));
  const rm = rollingMean(values, 50);
  const hasPvi = rows.length && Object.prototype.hasOwnProperty.call(rows[0], "PVI");
  const xKey = hasPvi ? "PVI" : "Index";
  const xLabels = rows.map((r, i) => (hasPvi ? String(r.PVI ?? "") : String(i)));

  const finite = [];
  for (const v of values) {
    if (typeof v === "number" && Number.isFinite(v)) finite.push(v);
  }
  if (!finite.length) return;

  const yMinRaw = Math.min(...finite, typeof limit === "number" ? -limit : Infinity);
  const yMaxRaw = Math.max(...finite, typeof limit === "number" ? limit : -Infinity);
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
    return { ticks, step, start, end };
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
    if (values.length <= 1) return left;
    return left + (i * plotW) / (values.length - 1);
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
  const xTickCount = Math.min(6, Math.max(2, values.length));
  const xIdxs = [];
  for (let k = 0; k < xTickCount; k++) {
    const idx = Math.round((k * (values.length - 1)) / (xTickCount - 1));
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
    const show = label.length > 10 ? `${label.slice(0, 4)}…${label.slice(-4)}` : label;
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
  ctx.fillText("Result", 0, 0);
  ctx.restore();

  // limit lines
  if (typeof limit === "number" && Number.isFinite(limit)) {
    ctx.strokeStyle = "rgba(255,60,60,0.75)";
    ctx.setLineDash([6, 6]);
    ctx.beginPath();
    ctx.moveTo(left, y(limit));
    ctx.lineTo(left + plotW, y(limit));
    ctx.moveTo(left, y(-limit));
    ctx.lineTo(left + plotW, y(-limit));
    ctx.stroke();
    ctx.setLineDash([]);
  }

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

  drawLine(values, "rgba(60,140,255,0.95)", 1.6);
  drawLine(rm, "rgba(255,180,0,0.95)", 1.2);

  // legend
  const legend = [
    { name: "Result", color: "rgba(60,140,255,0.95)", dash: [] },
    { name: "RollingMean(50)", color: "rgba(255,180,0,0.95)", dash: [] },
  ];
  if (typeof limit === "number" && Number.isFinite(limit)) {
    legend.push({ name: "±limit", color: "rgba(255,60,60,0.75)", dash: [6, 6] });
  }
  let lx = left + 10;
  const ly = top + 10;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.font = "12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
  for (const it of legend) {
    ctx.strokeStyle = it.color;
    ctx.lineWidth = 2;
    ctx.setLineDash(it.dash);
    ctx.beginPath();
    ctx.moveTo(lx, ly);
    ctx.lineTo(lx + 18, ly);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "rgba(56, 70, 92, 0.95)";
    ctx.fillText(it.name, lx + 24, ly);
    lx += 24 + ctx.measureText(it.name).width + 18;
  }

  ctx.restore();
}

function buildDownloadURL(colA, colB, op, formula) {
  const params = new URLSearchParams({ op });
  if (formula) {
    params.set("formula", formula);
  } else {
    params.set("colA", colA);
    params.set("colB", colB);
  }
  return `/api/download?${params.toString()}`;
}

async function main() {
  const datalist = document.getElementById("cols");
  const csvSelect = document.getElementById("csvFile");
  const currentCsvDom = document.getElementById("currentCsv");
  const uploadFile = document.getElementById("uploadFile");
  const btnUpload = document.getElementById("btnUpload");
  const punchCardsRoot = document.getElementById("punchCards");

  let currentColumns = [];
  const previewNInput = document.getElementById("previewN");
  const offsetInput = document.getElementById("offset");
  const pageInput = document.getElementById("page");
  const pageTotalInput = document.getElementById("pageTotal");
  const btnPrevPage = document.getElementById("btnPrevPage");
  const btnNextPage = document.getElementById("btnNextPage");
  const PAGE_SIZE = 20;
  let lastComputeArgs = null;
  let lastTotalPages = 0;
  let lastTotalCount = 0;

  // formula templates
  const tplNameInput = document.getElementById("tplName");
  const tplFormulaInput = document.getElementById("tplFormula");
  const tplDescInput = document.getElementById("tplDesc");
  const btnTplSave = document.getElementById("btnTplSave");
  const btnTplFromCurrent = document.getElementById("btnTplFromCurrent");
  const btnTplCancel = document.getElementById("btnTplCancel");
  const tplTableBody = document.querySelector("#tplTable tbody");
  const btnTplToggle = document.getElementById("btnTplToggle");
  const tplSectionBody = document.getElementById("tplSectionBody");

  // collapsible panels
  const btnUploadToggle = document.getElementById("btnUploadToggle");
  const uploadSectionBody = document.getElementById("uploadSectionBody");
  const btnChartToggle = document.getElementById("btnChartToggle");
  const chartSectionBody = document.getElementById("chartSectionBody");
  const btnPreviewToggle = document.getElementById("btnPreviewToggle");
  const previewSectionBody = document.getElementById("previewSectionBody");
  let editingTplId = null;
  let lastPreviewRows = null;
  let lastPreviewLimit = null;

  async function loadColumns() {
    datalist.innerHTML = "";
    const cols = await fetchJSON("/api/columns");
    currentColumns = cols.columns || [];
    for (const c of cols.columns) {
      const opt = document.createElement("option");
      opt.value = c;
      datalist.appendChild(opt);
    }
    renderPunchCards();
  }

  async function loadCsvList() {
    if (!csvSelect) return;
    const data = await fetchJSON("/api/csvs");
    csvSelect.innerHTML = "";
    for (const f of data.files || []) {
      const opt = document.createElement("option");
      opt.value = f.name;
      opt.textContent = f.name;
      if (f.name === data.current) opt.selected = true;
      csvSelect.appendChild(opt);
    }
    if (currentCsvDom && data.current) {
      currentCsvDom.textContent = data.current;
    }
  }

  const PUNCH_FORMULAS = [
    {
      id: "p1",
      title: "公式一",
      formula: "16002XL_Z[Z] + 0.40",
    },
    {
      id: "p2",
      title: "公式二",
      formula: "(32018SR[y]+32018SL[y]+16033SL[y]+16033SR[y])/2+0.49",
    },
    {
      id: "p3",
      title: "公式三",
      formula: "0.378*(16008SL[X]+16028SL[X])+0.122*(16008SR[X]+16028SR[X])-0.15",
    },
  ];

  function extractColTokens(formula) {
    const re = /[A-Za-z0-9_]+\[[^\]]+\]/g;
    return formula.match(re) || [];
  }

  function normalizeToken(token, colSet) {
    if (colSet.has(token)) return token;
    const m = token.match(/^(.+)\[([^\]]+)\]$/);
    if (!m) return token;
    const base = m[1];
    const metric = m[2];

    // 1) x/y/z/t -> X/Y/Z/T
    if (metric.length === 1) {
      const metricUp = metric.toUpperCase();
      const cand = `${base}[${metricUp}]`;
      if (colSet.has(cand)) return cand;
    }

    // 2) 16002XL_Z[Z] -> 16002XL[Z] (base endswith _metric)
    if (metric.length === 1) {
      const suf = `_${metric}`;
      if (base.toLowerCase().endsWith(suf.toLowerCase())) {
        const base2 = base.slice(0, -suf.length);
        const cand1 = `${base2}[${metric}]`;
        const cand2 = `${base2}[${metric.toUpperCase()}]`;
        if (colSet.has(cand1)) return cand1;
        if (colSet.has(cand2)) return cand2;
      }
    }

    return token;
  }

  function canonicalizeFormula(formula) {
    const colSet = new Set(currentColumns || []);
    const tokens = extractColTokens(formula);
    let out = formula;
    const missing = [];
    const rewrites = [];
    for (const tok of tokens) {
      const best = normalizeToken(tok, colSet);
      if (best !== tok) {
        rewrites.push(`${tok} -> ${best}`);
        out = out.split(tok).join(best);
      }
    }
    for (const tok of extractColTokens(out)) {
      if (!colSet.has(tok)) missing.push(tok);
    }
    return { formula: out, missing, rewrites };
  }

  function applyFormulaToUI(rawFormula, doCompute, statusEl) {
    const { formula, missing, rewrites } = canonicalizeFormula(rawFormula);
    document.getElementById("colA").value = "";
    document.getElementById("colB").value = "";
    const formulaInput = document.getElementById("formula");
    formulaInput.value = formula;
    formulaInput.focus();

    if (statusEl) {
      const parts = [];
      if (rewrites.length) parts.push(`已自动修正：${rewrites.join(", ")}`);
      if (missing.length) parts.push(`当前数据缺少列：${missing.join(", ")}`);
      statusEl.textContent = parts.join("；") || "已套用到公式输入框";
    }

    if (missing.length) {
      alert(`当前数据缺少列：\n${missing.join("\n")}`);
      return;
    }
    if (doCompute) document.getElementById("btnCompute").click();
  }

  function renderPunchCards() {
    if (!punchCardsRoot) return;
    punchCardsRoot.innerHTML = "";
    for (const item of PUNCH_FORMULAS) {
      const card = document.createElement("div");
      card.className = "card";

      const title = document.createElement("div");
      title.className = "card-title";
      title.textContent = item.title;

      const code = document.createElement("code");
      code.className = "code";
      code.textContent = item.formula;

      const actions = document.createElement("div");
      actions.className = "card-actions";

      const status = document.createElement("div");
      status.className = "card-status";
      status.textContent = "";

      const btnApply = document.createElement("button");
      btnApply.type = "button";
      btnApply.className = "secondary";
      btnApply.textContent = "套用";
      btnApply.addEventListener("click", () => applyFormulaToUI(item.formula, false, status));

      const btnApplyCompute = document.createElement("button");
      btnApplyCompute.type = "button";
      btnApplyCompute.textContent = "套用并计算";
      btnApplyCompute.addEventListener("click", () => applyFormulaToUI(item.formula, true, status));

      actions.appendChild(btnApply);
      actions.appendChild(btnApplyCompute);

      card.appendChild(title);
      card.appendChild(code);
      card.appendChild(actions);
      card.appendChild(status);
      punchCardsRoot.appendChild(card);
    }
  }

  function resetTplEditor() {
    editingTplId = null;
    if (tplNameInput) tplNameInput.value = "";
    if (tplFormulaInput) tplFormulaInput.value = "";
    if (tplDescInput) tplDescInput.value = "";
    if (btnTplSave) btnTplSave.textContent = "新增模板";
    if (btnTplCancel) btnTplCancel.disabled = true;
  }

  function fillTplEditor(tpl) {
    editingTplId = tpl.id;
    if (tplNameInput) tplNameInput.value = tpl.name || "";
    if (tplFormulaInput) tplFormulaInput.value = tpl.formula || "";
    if (tplDescInput) tplDescInput.value = tpl.description || "";
    if (btnTplSave) btnTplSave.textContent = "保存修改";
    if (btnTplCancel) btnTplCancel.disabled = false;
  }

  async function refreshTemplates() {
    if (!tplTableBody) return;
    const data = await fetchJSON("/api/formulas");
    const list = data.templates || [];
    tplTableBody.innerHTML = "";
    for (const tpl of list) {
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      tdId.textContent = String(tpl.id);
      tr.appendChild(tdId);

      const tdName = document.createElement("td");
      tdName.textContent = tpl.name || "";
      tr.appendChild(tdName);

      const tdVer = document.createElement("td");
      tdVer.textContent = String(tpl.version || "");
      tr.appendChild(tdVer);

      const tdFormula = document.createElement("td");
      tdFormula.textContent = tpl.formula || "";
      tr.appendChild(tdFormula);

      const tdUpdated = document.createElement("td");
      tdUpdated.textContent = tpl.updated_at || "";
      tr.appendChild(tdUpdated);

      const tdAct = document.createElement("td");
      const btnApply = document.createElement("button");
      btnApply.type = "button";
      btnApply.className = "secondary";
      btnApply.textContent = "套用";
      btnApply.addEventListener("click", () => applyFormulaToUI(tpl.formula || "", false, null));

      const btnApplyCompute = document.createElement("button");
      btnApplyCompute.type = "button";
      btnApplyCompute.textContent = "套用并计算";
      btnApplyCompute.addEventListener("click", () => applyFormulaToUI(tpl.formula || "", true, null));

      const btnEdit = document.createElement("button");
      btnEdit.type = "button";
      btnEdit.className = "secondary";
      btnEdit.textContent = "编辑";
      btnEdit.addEventListener("click", () => fillTplEditor(tpl));

      const btnVer = document.createElement("button");
      btnVer.type = "button";
      btnVer.className = "secondary";
      btnVer.textContent = "版本";
      btnVer.addEventListener("click", async () => {
        try {
          const vs = await fetchJSON(`/api/formulas/${tpl.id}/versions`);
          const lines = (vs.versions || []).map((v) => `v${v.version} @ ${v.updated_at}\n${v.formula}`).join("\n\n");
          alert(lines || "暂无版本记录");
        } catch (e) {
          alert(`获取版本失败：${e.message}`);
        }
      });

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "secondary";
      btnDel.textContent = "删除";
      btnDel.addEventListener("click", async () => {
        if (!confirm(`确认删除模板：${tpl.name} ?`)) return;
        try {
          await fetchJSON(`/api/formulas/${tpl.id}`, { method: "DELETE" });
          if (editingTplId === tpl.id) resetTplEditor();
          await refreshTemplates();
        } catch (e) {
          alert(`删除失败：${e.message}`);
        }
      });

      // compact button row
      tdAct.appendChild(btnApply);
      tdAct.appendChild(btnApplyCompute);
      tdAct.appendChild(btnEdit);
      tdAct.appendChild(btnVer);
      tdAct.appendChild(btnDel);
      tr.appendChild(tdAct);

      tplTableBody.appendChild(tr);
    }
  }

  await loadCsvList();
  await loadColumns();
  await refreshTemplates().catch(() => {});

  function setTplCollapsed(collapsed) {
    if (!tplSectionBody || !btnTplToggle) return;
    tplSectionBody.style.display = collapsed ? "none" : "";
    btnTplToggle.textContent = collapsed ? "▸" : "▾";
    btnTplToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem("fy_tpl_collapsed", collapsed ? "1" : "0");
    } catch (_) {}
  }

  if (btnTplToggle && tplSectionBody) {
    let collapsed = false;
    try {
      collapsed = localStorage.getItem("fy_tpl_collapsed") === "1";
    } catch (_) {}
    setTplCollapsed(collapsed);
    btnTplToggle.addEventListener("click", () => {
      const isCollapsed = tplSectionBody.style.display === "none";
      setTplCollapsed(!isCollapsed);
    });
  }

  function setUploadCollapsed(collapsed) {
    if (!uploadSectionBody || !btnUploadToggle) return;
    uploadSectionBody.style.display = collapsed ? "none" : "";
    btnUploadToggle.textContent = collapsed ? "\u25b8" : "\u25be";
    btnUploadToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem("fy_upload_collapsed", collapsed ? "1" : "0");
    } catch (_) {}
  }

  if (btnUploadToggle && uploadSectionBody) {
    let collapsed = false;
    try {
      collapsed = localStorage.getItem("fy_upload_collapsed") === "1";
    } catch (_) {}
    setUploadCollapsed(collapsed);
    btnUploadToggle.addEventListener("click", () => {
      const isCollapsed = uploadSectionBody.style.display === "none";
      setUploadCollapsed(!isCollapsed);
    });
  }

  function setChartCollapsed(collapsed) {
    if (!chartSectionBody || !btnChartToggle) return;
    chartSectionBody.style.display = collapsed ? "none" : "";
    btnChartToggle.textContent = collapsed ? "\u25b8" : "\u25be";
    btnChartToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem("fy_chart_collapsed", collapsed ? "1" : "0");
    } catch (_) {}
    if (!collapsed && lastPreviewRows && Array.isArray(lastPreviewRows)) {
      drawChart(lastPreviewRows, lastPreviewLimit);
    }
  }

  if (btnChartToggle && chartSectionBody) {
    let collapsed = false;
    try {
      collapsed = localStorage.getItem("fy_chart_collapsed") === "1";
    } catch (_) {}
    setChartCollapsed(collapsed);
    btnChartToggle.addEventListener("click", () => {
      const isCollapsed = chartSectionBody.style.display === "none";
      setChartCollapsed(!isCollapsed);
    });
  }

  function setPreviewCollapsed(collapsed) {
    if (!previewSectionBody || !btnPreviewToggle) return;
    previewSectionBody.style.display = collapsed ? "none" : "";
    btnPreviewToggle.textContent = collapsed ? "\u25b8" : "\u25be";
    btnPreviewToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem("fy_preview_collapsed", collapsed ? "1" : "0");
    } catch (_) {}
  }

  if (btnPreviewToggle && previewSectionBody) {
    let collapsed = false;
    try {
      collapsed = localStorage.getItem("fy_preview_collapsed") === "1";
    } catch (_) {}
    setPreviewCollapsed(collapsed);
    btnPreviewToggle.addEventListener("click", () => {
      const isCollapsed = previewSectionBody.style.display === "none";
      setPreviewCollapsed(!isCollapsed);
    });
  }

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    if (!lastPreviewRows || !Array.isArray(lastPreviewRows)) return;
    if (chartSectionBody && chartSectionBody.style.display === "none") return;
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawChart(lastPreviewRows, lastPreviewLimit);
    }, 120);
  });

  if (btnUpload && uploadFile) {
    btnUpload.addEventListener("click", async () => {
      const f = uploadFile.files && uploadFile.files[0];
      if (!f) {
        alert("请选择要导入的文件（.csv 或 .txt）");
        return;
      }
      btnUpload.disabled = true;
      try {
        const fd = new FormData();
        fd.append("file", f);
        const res = await fetch("/api/upload", { method: "POST", body: fd });
        if (res.status === 401) {
          window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
          return;
        }
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
 
        await loadCsvList();
        if (csvSelect && data.selected) {
          csvSelect.value = data.selected;
        }
        await loadColumns();
        await loadCsvList();
        uploadFile.value = "";
        alert(`导入成功：${data.selected}`);
      } catch (e) {
        alert(`导入失败：${e.message}`);
      } finally {
        btnUpload.disabled = false;
      }
    });
  }

  if (csvSelect) {
    csvSelect.addEventListener("change", async () => {
      const name = csvSelect.value;
      if (!name) return;
      try {
        await fetchJSON("/api/csvs/select", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        await loadColumns();
        await loadCsvList();
      } catch (e) {
        alert(`切换 CSV 失败：${e.message}`);
      }
    });
  }

  const btnCompute = document.getElementById("btnCompute");
  const btnSave = document.getElementById("btnSave");
  const btnDownload = document.getElementById("btnDownload");
  const formulaInput = document.getElementById("formula");
  let lastRequest = null;

  function currentPage() {
    const v = Number((pageInput && pageInput.value) || "1");
    return Number.isFinite(v) && v > 0 ? Math.floor(v) : 1;
  }

  function setPage(p) {
    if (!pageInput) return;
    pageInput.value = String(Math.max(1, Math.floor(p)));
  }

  function getPreviewWindow() {
    const total = Math.max(0, Number(lastTotalCount || 0));
    const off = Math.max(0, Math.floor(Number((offsetInput && offsetInput.value) || "0") || 0));
    const want = Math.max(1, Math.floor(Number((previewNInput && previewNInput.value) || "200") || 200));
    const avail = Math.max(0, total - off);
    const win = Math.min(want, avail);
    return { total, off, want, win };
  }

  function setPagination() {
    const { win } = getPreviewWindow();
    lastTotalPages = Math.max(1, Math.ceil(win / PAGE_SIZE));
    if (pageTotalInput) pageTotalInput.value = String(lastTotalPages);
    const p = Math.min(currentPage(), lastTotalPages);
    setPage(p);
    if (btnPrevPage) btnPrevPage.disabled = !lastComputeArgs || p <= 1;
    if (btnNextPage) btnNextPage.disabled = !lastComputeArgs || p >= lastTotalPages;
  }

  async function runCompute(page) {
    const colA = document.getElementById("colA").value.trim();
    const colB = document.getElementById("colB").value.trim();
    const op = document.getElementById("op").value;
    const formula = formulaInput.value.trim();
    const limitStr = document.getElementById("limit").value.trim();
    const limit = limitStr === "" ? null : Number(limitStr);

    const p = Math.max(1, Math.floor(page || 1));
    const off0 = Math.max(0, Math.floor(Number((offsetInput && offsetInput.value) || "0") || 0));
    const previewTotal = Math.max(1, Math.floor(Number((previewNInput && previewNInput.value) || "200") || 200));
    const previewN = PAGE_SIZE;
    const offset = off0 + (p - 1) * PAGE_SIZE;

    btnCompute.disabled = true;
    btnSave.disabled = true;
    btnDownload.disabled = true;
    btnDownload.onclick = null;
    try {
      const data = await fetchJSON("/api/compute", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ colA, colB, op, previewN, offset, limit, formula }),
      });
      setStats(data.stats);
      setPreview(data.previewColumns || ["idx", "Result"], data.previewRows || []);
      drawChart(data.previewRows || [], data.stats.limit);
      lastPreviewRows = data.previewRows || [];
      lastPreviewLimit = data.stats ? data.stats.limit : null;

      const href = buildDownloadURL(colA, colB, op, formula);
      btnDownload.disabled = false;
      btnDownload.onclick = () => {
        window.location.href = href;
      };

      lastRequest = { colA, colB, op, limit, formula };
      lastComputeArgs = { colA, colB, op, limit, formula };
      lastTotalCount = (data.stats && data.stats.count_total) || 0;
      setPagination();
      const { win } = getPreviewWindow();
      const maxP = Math.max(1, Math.ceil(win / PAGE_SIZE));
      setPage(Math.min(p, maxP));
      btnSave.disabled = false;
    } catch (e) {
      alert(`计算失败：${e.message}`);
    } finally {
      btnCompute.disabled = false;
    }
  }

  btnCompute.addEventListener("click", async () => {
    await runCompute(1);
  });

  btnSave.addEventListener("click", async () => {
    if (!lastRequest) {
      alert("请先完成一次计算");
      return;
    }
    btnSave.disabled = true;
    try {
      const payload = { ...lastRequest };
      const data = await fetchJSON("/api/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      alert(`保存成功：run ${data.runId}`);
    } catch (e) {
      alert(`保存失败：${e.message}`);
    } finally {
      btnSave.disabled = false;
    }
  });

  if (btnPrevPage) {
    btnPrevPage.addEventListener("click", async () => {
      if (!lastComputeArgs) return;
      await runCompute(Math.max(1, currentPage() - 1));
    });
  }
  if (btnNextPage) {
    btnNextPage.addEventListener("click", async () => {
      if (!lastComputeArgs) return;
      await runCompute(Math.min(lastTotalPages || 1, currentPage() + 1));
    });
  }
  if (pageInput) {
    pageInput.addEventListener("change", async () => {
      if (!lastComputeArgs) return;
      await runCompute(currentPage());
    });
  }

  if (previewNInput) {
    previewNInput.addEventListener("change", () => {
      if (!lastComputeArgs) return;
      setPagination();
    });
  }
  if (offsetInput) {
    offsetInput.addEventListener("change", () => {
      if (!lastComputeArgs) return;
      setPagination();
    });
  }

  if (btnTplFromCurrent) {
    btnTplFromCurrent.addEventListener("click", () => {
      const f = (document.getElementById("formula").value || "").trim();
      if (!f) {
        alert("当前公式为空");
        return;
      }
      if (tplFormulaInput) tplFormulaInput.value = f;
      if (tplNameInput) tplNameInput.focus();
    });
  }
  if (btnTplCancel) {
    btnTplCancel.addEventListener("click", () => resetTplEditor());
  }
  if (btnTplSave) {
    btnTplSave.addEventListener("click", async () => {
      const payload = {
        name: (tplNameInput && tplNameInput.value || "").trim(),
        formula: (tplFormulaInput && tplFormulaInput.value || "").trim(),
        description: (tplDescInput && tplDescInput.value || "").trim(),
      };
      if (!payload.name || !payload.formula) {
        alert("模板名和公式不能为空");
        return;
      }
      btnTplSave.disabled = true;
      try {
        if (editingTplId) {
          await fetchJSON(`/api/formulas/${editingTplId}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
        } else {
          await fetchJSON("/api/formulas", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
        }
        resetTplEditor();
        await refreshTemplates();
      } catch (e) {
        alert(`保存失败：${e.message}`);
      } finally {
        btnTplSave.disabled = false;
      }
    });
  }
}

main().catch((e) => alert(`初始化失败：${e.message}`));
