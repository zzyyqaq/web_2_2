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
    ["有效样本", stats.count_valid],
    ["RMSE", stats.rmse],
    ["MAE", stats.mae],
    ["Mean Error", stats.mean_error],
    ["limit", stats.limit],
  ];
  if (stats.confusion) {
    items.push(["Acc", stats.confusion.accuracy]);
    items.push(["Precision", stats.confusion.precision]);
    items.push(["Recall", stats.confusion.recall]);
    items.push(["TP", stats.confusion.tp]);
    items.push(["TN", stats.confusion.tn]);
    items.push(["FP", stats.confusion.fp]);
    items.push(["FN", stats.confusion.fn]);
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

function setStatsInto(rootId, stats) {
  const root = document.getElementById(rootId);
  if (!root) return;
  const items = [
    ["总行数", stats.count_total],
    ["有效样本", stats.count_valid],
    ["RMSE", stats.rmse],
    ["MAE", stats.mae],
    ["Mean Error", stats.mean_error],
  ];
  root.innerHTML = "";
  for (const [k, v] of items) {
    const div = document.createElement("div");
    div.className = "stat";
    div.innerHTML = `<div class="k">${k}</div><div class="v">${fmt(v)}</div>`;
    root.appendChild(div);
  }
}

function setPreviewInto(tableId, columns, rows) {
  const table = document.getElementById(tableId);
  if (!table) return;
  const theadRow = table.querySelector("thead tr");
  theadRow.innerHTML = "";
  for (const col of columns) {
    const th = document.createElement("th");
    th.textContent = col;
    theadRow.appendChild(th);
  }

  const tbody = table.querySelector("tbody");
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

function drawChart(rows, limit) {
  const canvas = document.getElementById("chart");
  const prepared = prepareChartCanvas(canvas);
  if (!prepared) return;
  const { ctx, W, H } = prepared;

  const yTrue = rows.map((r) => (typeof r.true_value === "number" ? r.true_value : null));
  const yPred = rows.map((r) => (typeof r.predicted_value === "number" ? r.predicted_value : null));
  const finite = [];
  for (const v of [...yTrue, ...yPred]) {
    if (typeof v === "number" && Number.isFinite(v)) finite.push(v);
  }
  const min = finite.length ? Math.min(...finite, -(limit ?? 0)) : -(limit ?? 1);
  const max = finite.length ? Math.max(...finite, +(limit ?? 0)) : +(limit ?? 1);
  const pad = 0.1 * (max - min || 1);
  const yMin = min - pad;
  const yMax = max + pad;

  const left = 50;
  const right = 10;
  const top = 10;
  const bottom = 30;

  const plotW = W - left - right;
  const plotH = H - top - bottom;

  function x(i) {
    if (rows.length <= 1) return left;
    return left + (i * plotW) / (rows.length - 1);
  }
  function y(v) {
    return top + ((yMax - v) * plotH) / (yMax - yMin);
  }

  ctx.strokeStyle = "rgba(159,178,200,0.4)";
  ctx.beginPath();
  ctx.moveTo(left, top);
  ctx.lineTo(left, top + plotH);
  ctx.lineTo(left + plotW, top + plotH);
  ctx.stroke();

  ctx.fillStyle = "rgba(159,178,200,0.9)";
  ctx.font = "12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
  ctx.fillText(fmt(yMax), 4, 14);
  ctx.fillText(fmt(yMin), 4, top + plotH);

  if (typeof limit === "number" && Number.isFinite(limit)) {
    ctx.strokeStyle = "rgba(255,60,60,0.7)";
    ctx.setLineDash([6, 6]);
    ctx.beginPath();
    ctx.moveTo(left, y(limit));
    ctx.lineTo(left + plotW, y(limit));
    ctx.moveTo(left, y(-limit));
    ctx.lineTo(left + plotW, y(-limit));
    ctx.stroke();
    ctx.setLineDash([]);
  }

  function drawLine(values, color) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < values.length; i++) {
      const v = values[i];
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

  drawLine(yTrue, "rgba(60,140,255,0.9)");
  drawLine(yPred, "rgba(255,180,0,0.9)");
}

async function main() {
  const fileSelect = document.getElementById("lstmFile");
  const imageSelect = document.getElementById("lstmImage");
  const resultImg = document.getElementById("resultImg");
  const trendFileSelect = document.getElementById("trendFile");
  const trendImageSelect = document.getElementById("trendImage");
  const trendImg = document.getElementById("trendImg");
  const btnLoadTrend = document.getElementById("btnLoadTrend");
  const btnLoad = document.getElementById("btnLoad");

  let lastChartRows = null;
  let lastChartLimit = null;
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    if (!lastChartRows || !Array.isArray(lastChartRows)) return;
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawChart(lastChartRows, lastChartLimit);
    }, 120);
  });

  async function loadFileList() {
    const data = await fetchJSON("/api/lstm/files");
    fileSelect.innerHTML = "";
    for (const f of data.files || []) {
      const opt = document.createElement("option");
      opt.value = f.name;
      opt.textContent = f.name;
      fileSelect.appendChild(opt);
    }
  }

  async function loadImageList() {
    if (!imageSelect) return;
    const data = await fetchJSON("/api/lstm/images");
    imageSelect.innerHTML = "";
    for (const f of data.files || []) {
      const opt = document.createElement("option");
      opt.value = f.name;
      opt.textContent = f.name;
      imageSelect.appendChild(opt);
    }

    // 兼容：优先选择 result.png / resuslt.png（历史文件名）
    const prefer = ["result.png", "resuslt.png"];
    for (const p of prefer) {
      const found = Array.from(imageSelect.options).find((o) => o.value === p);
      if (found) {
        imageSelect.value = p;
        break;
      }
    }
  }

  function updateImage() {
    if (!imageSelect || !resultImg) return;
    const name = imageSelect.value;
    if (!name) {
      resultImg.removeAttribute("src");
      return;
    }
    const params = new URLSearchParams({ name, t: String(Date.now()) });
    resultImg.src = `/api/lstm/image?${params.toString()}`;
  }

  async function loadTrendFileList() {
    if (!trendFileSelect) return;
    const data = await fetchJSON("/api/lstm_trend/files");
    trendFileSelect.innerHTML = "";
    for (const f of data.files || []) {
      const opt = document.createElement("option");
      opt.value = f.name;
      opt.textContent = f.name;
      trendFileSelect.appendChild(opt);
    }
    const prefer = ["predict_results.csv"];
    for (const p of prefer) {
      const found = Array.from(trendFileSelect.options).find((o) => o.value === p);
      if (found) {
        trendFileSelect.value = p;
        break;
      }
    }
  }

  async function loadTrendImageList() {
    if (!trendImageSelect) return;
    const data = await fetchJSON("/api/lstm_trend/images");
    trendImageSelect.innerHTML = "";
    for (const f of data.files || []) {
      const opt = document.createElement("option");
      opt.value = f.name;
      opt.textContent = f.name;
      trendImageSelect.appendChild(opt);
    }
    const prefer = ["output.png"];
    for (const p of prefer) {
      const found = Array.from(trendImageSelect.options).find((o) => o.value === p);
      if (found) {
        trendImageSelect.value = p;
        break;
      }
    }
  }

  function updateTrendImage() {
    if (!trendImageSelect || !trendImg) return;
    const name = trendImageSelect.value;
    if (!name) {
      trendImg.removeAttribute("src");
      return;
    }
    const params = new URLSearchParams({ name, t: String(Date.now()) });
    trendImg.src = `/api/lstm_trend/image?${params.toString()}`;
  }

  async function loadTrendData() {
    if (!trendFileSelect) return;
    const name = trendFileSelect.value;
    const previewN = Number(document.getElementById("previewN").value || 200);
    const offset = Number(document.getElementById("offset").value || 0);

    if (btnLoadTrend) btnLoadTrend.disabled = true;
    try {
      const params = new URLSearchParams({
        name,
        previewN: String(previewN),
        offset: String(offset),
      });
      const data = await fetchJSON(`/api/lstm_trend/data?${params.toString()}`);
      setStatsInto("trendStats", data.stats || {});
      setPreviewInto("trendTable", data.columns || [], data.rows || []);
    } catch (e) {
      alert(`加载趋势失败：${e.message}`);
    } finally {
      if (btnLoadTrend) btnLoadTrend.disabled = false;
    }
  }

  async function loadData() {
    const name = fileSelect.value;
    const previewN = Number(document.getElementById("previewN").value || 200);
    const offset = Number(document.getElementById("offset").value || 0);
    const limitStr = document.getElementById("limit").value.trim();
    const limit = limitStr === "" ? null : Number(limitStr);

    btnLoad.disabled = true;
    try {
      const params = new URLSearchParams({
        name,
        previewN: String(previewN),
        offset: String(offset),
      });
      if (limit !== null && Number.isFinite(limit)) params.set("limit", String(limit));
      const data = await fetchJSON(`/api/lstm/data?${params.toString()}`);
      setStats(data.stats || {});
      setPreview(data.columns || [], data.rows || []);
      lastChartRows = data.rows || [];
      lastChartLimit = (data.stats || {}).limit;
      drawChart(lastChartRows, lastChartLimit);
    } catch (e) {
      alert(`加载失败：${e.message}`);
    } finally {
      btnLoad.disabled = false;
    }
  }

  await loadFileList();
  await loadImageList();
  await loadTrendFileList();
  await loadTrendImageList();
  btnLoad.addEventListener("click", loadData);
  fileSelect.addEventListener("change", loadData);
  if (imageSelect) imageSelect.addEventListener("change", updateImage);
  if (trendImageSelect) trendImageSelect.addEventListener("change", updateTrendImage);
  if (trendFileSelect) trendFileSelect.addEventListener("change", loadTrendData);
  if (btnLoadTrend) btnLoadTrend.addEventListener("click", loadTrendData);

  updateImage();
  updateTrendImage();
  if (fileSelect.value) await loadData();
  if (trendFileSelect && trendFileSelect.value) await loadTrendData();
}

main().catch((e) => alert(`初始化失败：${e.message}`));
