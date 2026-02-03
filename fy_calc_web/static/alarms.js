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

const ALARMS_STATE_KEY = "fy_alarms_state_v1";
const DETAIL_TOGGLE_KEY = "fy_alarm_detail_collapsed";

function readAlarmsState() {
  try {
    const raw = localStorage.getItem(ALARMS_STATE_KEY);
    if (!raw) return {};
    const obj = JSON.parse(raw);
    return obj && typeof obj === "object" ? obj : {};
  } catch (_) {
    return {};
  }
}

function writeAlarmsState(next) {
  try {
    localStorage.setItem(ALARMS_STATE_KEY, JSON.stringify(next || {}));
  } catch (_) {}
}

function setQueryReportId(reportId) {
  try {
    const qs = new URLSearchParams(window.location.search || "");
    const id = reportId == null ? "" : String(reportId);
    if (!id) qs.delete("report");
    else qs.set("report", id);
    const next = qs.toString();
    const url = next ? `${window.location.pathname}?${next}` : window.location.pathname;
    window.history.replaceState({}, "", url);
  } catch (_) {}
}

function fmt(v) {
  if (v === null || v === undefined) return "-";
  if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(6).replace(/\.?0+$/, "") : "NaN";
  return String(v);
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

  const nums = (Array.isArray(values) ? values : [])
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
  const vals = rs
    .map((r) => (typeof r.value === "number" ? r.value : Number(r.value)))
    .map((v) => (Number.isFinite(v) ? v : null));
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
    for (const [name, v] of [
      ["LSL", lslN],
      ["USL", uslN],
    ]) {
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

  const yLabels = [
    ["max", hi],
    ["min", lo],
  ];
  for (const [_, v] of yLabels) {
    const t = document.createElementNS("http://www.w3.org/2000/svg", "text");
    t.setAttribute("x", String(x0 - 6));
    t.setAttribute("y", String(yMap(v) + 3));
    t.setAttribute("text-anchor", "end");
    t.setAttribute("font-size", "10");
    t.setAttribute("fill", "rgba(93, 106, 128, 0.85)");
    t.textContent = fmt(v);
    svg.appendChild(t);
  }

  const n = finite.length;
  const points = [];
  const xs = [];
  for (let i = 0; i < rs.length; i++) {
    const v = vals[i];
    if (v == null) continue;
    const xi = n <= 1 ? 0 : xs.length / (n - 1);
    const x = x0 + xi * (x1 - x0);
    xs.push(x);
    points.push(`${x.toFixed(2)},${yMap(v).toFixed(2)}`);
  }

  const pl = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
  pl.setAttribute("points", points.join(" "));
  pl.setAttribute("fill", "none");
  pl.setAttribute("stroke", "rgba(22, 119, 255, 0.95)");
  pl.setAttribute("stroke-width", "2");
  pl.setAttribute("stroke-linecap", "round");
  pl.setAttribute("stroke-linejoin", "round");
  svg.appendChild(pl);

  if (xs.length) {
    const first = rs[0]?.timestamp ? String(rs[0].timestamp) : "t0";
    const last = rs[rs.length - 1]?.timestamp ? String(rs[rs.length - 1].timestamp) : `t${rs.length - 1}`;
    const tx1 = document.createElementNS("http://www.w3.org/2000/svg", "text");
    tx1.setAttribute("x", String(x0));
    tx1.setAttribute("y", String(h - 8));
    tx1.setAttribute("text-anchor", "start");
    tx1.setAttribute("font-size", "10");
    tx1.setAttribute("fill", "rgba(93, 106, 128, 0.85)");
    tx1.textContent = first;
    svg.appendChild(tx1);

    const tx2 = document.createElementNS("http://www.w3.org/2000/svg", "text");
    tx2.setAttribute("x", String(x1));
    tx2.setAttribute("y", String(h - 8));
    tx2.setAttribute("text-anchor", "end");
    tx2.setAttribute("font-size", "10");
    tx2.setAttribute("fill", "rgba(93, 106, 128, 0.85)");
    tx2.textContent = last;
    svg.appendChild(tx2);
  }

  return svg;
}

function formatRefPoints(refPoints) {
  if (!refPoints) return "";
  const parts = [];
  for (const key of Object.keys(refPoints || {})) {
    const cols = refPoints[key] || [];
    if (Array.isArray(cols) && cols.length) {
      parts.push(`${key} <- ${cols.join(", ")}`);
    }
  }
  return parts.length ? `参考点(列名)：${parts.join("; ")}` : "";
}

function renderRefPanel(el, panel) {
  if (!el) return;
  clearNode(el);
  if (!panel || !panel.groups || !Array.isArray(panel.groups) || panel.groups.length === 0) {
    el.style.display = "none";
    return;
  }
  el.style.display = "block";
  const title = document.createElement("div");
  title.className = "ref-panel-title";
  const k = Number(panel.k || 20);
  const asOf = panel.asOf || {};
  const asOfParts = [asOf.pvi ? `PVI=${String(asOf.pvi)}` : null, asOf.timestamp ? `t=${String(asOf.timestamp)}` : null].filter(Boolean);
  title.textContent = `参考点面板（最近${Number.isFinite(k) ? k : 20}条实测）${asOfParts.length ? " | " + asOfParts.join(" ") : ""}`;
  el.appendChild(title);

  for (const g of panel.groups || []) {
    const feat = String(g.feature || "").trim();
    if (feat) {
      const gh = document.createElement("div");
      gh.className = "ref-group-title";
      gh.textContent = `目标列：${feat}`;
      el.appendChild(gh);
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
          const cells = [
            row.pvi || "",
            row.timestamp || "",
            fmt(row.value),
            oosText,
          ];
          for (const c of cells) {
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
      el.appendChild(details);
    }
  }
}

function showAlarmRefPoints(text) {
  const el = document.getElementById("alarmRefPoints");
  if (!el) return;
  if (!text) {
    el.textContent = "";
    el.style.display = "none";
    return;
  }
  el.textContent = text;
  el.style.display = "block";
}

function setConfusionStats(conf) {
  const root = document.getElementById("confusionStats");
  if (!root) return;
  root.innerHTML = "";
  if (!conf) {
    const div = document.createElement("div");
    div.className = "hint";
    div.textContent = "暂无评估指标";
    root.appendChild(div);
    return;
  }
  const items = [
    ["TP", conf.tp],
    ["FP", conf.fp],
    ["TN", conf.tn],
    ["FN", conf.fn],
    ["EventRecall(BC)", conf.event_recall],
    ["Events(hit/total)", conf.event_hit != null && conf.event_n != null ? `${conf.event_hit}/${conf.event_n}` : "-"],
    ["Precision", conf.precision],
    ["Recall", conf.recall],
    ["F1", conf.f1],
    ["Accuracy", conf.accuracy],
    ["LSL", conf.lsl],
    ["USL", conf.usl],
    ["n(valid)", conf.n],
  ];
  for (const [k, v] of items) {
    const div = document.createElement("div");
    div.className = "stat";
    div.innerHTML = `<div class="k">${k}</div><div class="v">${fmt(v)}</div>`;
    root.appendChild(div);
  }
}

async function main() {
  const tableBody = document.querySelector("#alarmTable tbody");
  const specPath = document.getElementById("specPath");
  const detailPanel = document.getElementById("detailPanel");
  const detailTitle = document.getElementById("detailTitle");
  const btnDownloadReport = document.getElementById("btnDownloadReport");
  const eventBody = document.querySelector("#eventTable tbody");
  const kindSelect = document.getElementById("kind");
  const alarmRefPoints = document.getElementById("alarmRefPoints");
  const alarmRefPanelBox = document.getElementById("alarmRefPanel");
  // Mode A: prediction-side only (hide TP/FP/FN/TN-related UI)
  if (kindSelect) {
    try {
      for (const opt of Array.from(kindSelect.options || [])) {
        if (String(opt.value) !== "pred") opt.remove();
      }
      kindSelect.value = "pred";
      if (kindSelect.options && kindSelect.options.length) {
        kindSelect.options[0].textContent = "仅预测侧事件";
      }
      kindSelect.disabled = true;
    } catch (_) {}
  }
  try {
    const missInput = document.querySelector('#baseStatusBox input[value="MISS_*"]');
    const missLabel = missInput ? missInput.closest("label") : null;
    if (missLabel) missLabel.remove();
  } catch (_) {}
  try {
    const confRoot = document.getElementById("confusionStats");
    if (confRoot) {
      confRoot.style.display = "none";
      const h2 = confRoot.previousElementSibling;
      if (h2 && h2.tagName === "H2") h2.style.display = "none";
    }
  } catch (_) {}
  try {
    for (const p of Array.from(document.querySelectorAll("p.hint") || [])) {
      const t = (p && p.textContent) || "";
      if (t.includes("TP/FP") || t.includes("FN") || t.includes("MISS_")) {
        p.style.display = "none";
      }
    }
  } catch (_) {}
  const baseStatusBox = document.getElementById("baseStatusBox");
  const baseStatusSummary = document.getElementById("baseStatusSummary");
  const baseStatusChecks = baseStatusBox
    ? Array.from(baseStatusBox.querySelectorAll('input[type="checkbox"][data-role="base-status"]'))
    : [];
  function displayBaseStatus(v) {
    const s = String(v || "");
    if (s === "BC_*") return "B_*";
    if (s.startsWith("BC_")) return s.replace(/^BC_/, "B_");
    return s;
  }
  try {
    const bcInput = baseStatusBox && baseStatusBox.querySelector('input[type="checkbox"][value="BC_*"]');
    if (bcInput) {
      const label = typeof bcInput.closest === "function" ? bcInput.closest("label") : null;
      if (label) {
        for (const n of Array.from(label.childNodes || [])) {
          if (n && n.nodeType === 3) n.textContent = String(n.textContent || "").replace(/BC_\*/g, "B_*");
        }
      }
    }
  } catch (_) {}
  const pageInput = document.getElementById("page");
  const pageTotalInput = document.getElementById("pageTotal");
  const btnPrevPage = document.getElementById("btnPrevPage");
  const btnNextPage = document.getElementById("btnNextPage");
  const PAGE_SIZE = 20;
  const btnAlarmListToggle = document.getElementById("btnAlarmListToggle");
  const alarmListBody = document.getElementById("alarmListBody");
  const btnDetailToggle = document.getElementById("btnDetailToggle");
  const detailBody = document.getElementById("detailBody");

  let currentReportId = null;
  let lastTotalEvents = 0;
  let currentLimits = { lsl: null, usl: null };

  const saved = readAlarmsState();
  if (kindSelect && saved.kind) {
    const opt = Array.from(kindSelect.options).find((o) => o.value === String(saved.kind));
    if (opt) kindSelect.value = opt.value;
  }
  if (pageInput && saved.page) {
    const v = Number(saved.page);
    if (Number.isFinite(v) && v > 0) pageInput.value = String(Math.floor(v));
  }

  function setAlarmListCollapsed(collapsed) {
    if (!btnAlarmListToggle || !alarmListBody) return;
    alarmListBody.style.display = collapsed ? "none" : "";
    btnAlarmListToggle.textContent = collapsed ? "▸" : "▾";
    btnAlarmListToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem("fy_alarm_list_collapsed", collapsed ? "1" : "0");
    } catch {}
  }

  function setDetailCollapsed(collapsed) {
    if (!btnDetailToggle || !detailBody) return;
    detailBody.style.display = collapsed ? "none" : "";
    btnDetailToggle.textContent = collapsed ? "▸" : "▾";
    btnDetailToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem(DETAIL_TOGGLE_KEY, collapsed ? "1" : "0");
    } catch {}
  }

  if (btnAlarmListToggle && alarmListBody) {
    let collapsed = false;
    try {
      collapsed = localStorage.getItem("fy_alarm_list_collapsed") === "1";
    } catch {}
    setAlarmListCollapsed(collapsed);
    btnAlarmListToggle.addEventListener("click", () => {
      const isCollapsed = alarmListBody.style.display === "none";
      setAlarmListCollapsed(!isCollapsed);
    });
  }

  if (btnDetailToggle && detailBody) {
    let collapsed = false;
    try {
      collapsed = localStorage.getItem(DETAIL_TOGGLE_KEY) === "1";
    } catch {}
    setDetailCollapsed(collapsed);
    btnDetailToggle.addEventListener("click", () => {
      const isCollapsed = detailBody.style.display === "none";
      setDetailCollapsed(!isCollapsed);
    });
  }

  function currentPage() {
    const v = Number((pageInput && pageInput.value) || "1");
    return Number.isFinite(v) && v > 0 ? Math.floor(v) : 1;
  }
  function currentBaseFilter() {
    if (!baseStatusChecks.length) return "";
    const values = baseStatusChecks
      .filter((c) => c && c.checked)
      .map((c) => String(c.value || "").trim())
      .filter(Boolean);
    return values.join(",");
  }
  function setBaseSummary() {
    if (!baseStatusSummary) return;
    const values = currentBaseFilter()
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!values.length) {
      baseStatusSummary.textContent = "全部";
      return;
    }
    if (values.length <= 2) {
      baseStatusSummary.textContent = `已选 ${values.length}：${values.map(displayBaseStatus).join(",")}`;
      return;
    }
    baseStatusSummary.textContent = `已选 ${values.length} 项`;
  }
  function applySavedBaseFilter(raw) {
    if (!baseStatusChecks.length) return;
    const values = new Set(
      String(raw || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
    );
    for (const c of baseStatusChecks) {
      c.checked = values.has(String(c.value));
    }
  }
  function setPage(p) {
    if (!pageInput) return;
    pageInput.value = String(Math.max(1, Math.floor(p)));
  }

  if (saved.base) applySavedBaseFilter(saved.base);
  setBaseSummary();

  function setPagination() {
    const totalPages = Math.max(1, Math.ceil(Math.max(0, lastTotalEvents) / PAGE_SIZE));
    if (pageTotalInput) pageTotalInput.value = String(totalPages);
    const p = Math.min(currentPage(), totalPages);
    setPage(p);
    if (btnPrevPage) btnPrevPage.disabled = !currentReportId || p <= 1;
    if (btnNextPage) btnNextPage.disabled = !currentReportId || p >= totalPages;
  }

  function renderEvents(rows) {
    if (!eventBody) return;
    eventBody.innerHTML = "";
    const lsl = Number(currentLimits && currentLimits.lsl);
    const usl = Number(currentLimits && currentLimits.usl);
    for (const r of rows || []) {
      const tr = document.createElement("tr");
      const baseStatusRaw = String(r.base_status ?? "");
      const baseStatusShown = baseStatusRaw.startsWith("BC_") ? baseStatusRaw.replace(/^BC_/, "B_") : baseStatusRaw;
      const cols = [
        fmt(r.idx),
        fmt(r.step),
        fmt(r.ts),
        fmt(r.predicted),
        fmt(r.true_value),
        fmt(r.label),
        baseStatusShown,
        Number.isFinite(lsl) ? fmt(lsl) : "",
        Number.isFinite(usl) ? fmt(usl) : "",
        String(r.pvi ?? ""),
      ];
      for (const v of cols) {
        const td = document.createElement("td");
        td.textContent = v;
        tr.appendChild(td);
      }
      eventBody.appendChild(tr);
    }
  }

  async function loadEvents(page) {
    if (!currentReportId) return;
    const p = Math.max(1, Math.floor(page || 1));
    // Keep page state in sync so next/prev works across multiple pages.
    setPage(p);
    const offset = (p - 1) * PAGE_SIZE;
    const kind = (kindSelect && kindSelect.value) || "all";
    const base = currentBaseFilter();
    const data = await fetchJSON(
      `/api/alarms/${currentReportId}/events?offset=${offset}&n=${PAGE_SIZE}&kind=${encodeURIComponent(kind)}${
        base ? `&base=${encodeURIComponent(base)}` : ""
      }`
    );
    lastTotalEvents = Number(data.total || 0);
    renderEvents(data.rows || []);
    setPagination();
  }

  async function loadDetail(reportId) {
    currentReportId = reportId;
    setQueryReportId(reportId);
    writeAlarmsState({
      kind: (kindSelect && kindSelect.value) || "all",
      base: currentBaseFilter(),
      page: currentPage(),
      report: reportId,
      updatedAt: Date.now(),
    });
    if (btnDownloadReport) btnDownloadReport.disabled = true;
    const d = await fetchJSON(`/api/alarms/${reportId}`);
    currentLimits = { lsl: d.lsl, usl: d.usl };
    if (detailPanel) detailPanel.style.display = "";
    if (detailTitle) {
      detailTitle.textContent = `#${d.id}  ${d.feature_col}  (${d.model_id})  alarms=${d.n_alarm}/${d.n_total}  LSL=${fmt(
        d.lsl
      )}, USL=${fmt(d.usl)}`;
    }
    setConfusionStats(d.confusion);
    lastTotalEvents = Number(d.n_events || d.n_alarm || 0);
    setPage(1);
    setPagination();
    await loadEvents(1);
    if (btnDownloadReport) {
      btnDownloadReport.disabled = false;
      btnDownloadReport.onclick = () => {
        window.location.href = `/api/alarms/${reportId}/download`;
      };
    }

    // Load reference-point panel (if available) into the current report section.
    try {
      await showRefPanelForReport(reportId);
    } catch (_) {
      showAlarmRefPoints("");
      renderRefPanel(alarmRefPanelBox, null);
    }
  }

  async function showRefPanelForReport(reportId) {
    if (!alarmRefPanelBox) return;
    showAlarmRefPoints("");
    renderRefPanel(alarmRefPanelBox, null);
    const data = await fetchJSON(`/api/ingest/ref-panel?reportId=${reportId}`);
    showAlarmRefPoints(formatRefPoints(data.ref_points || {}));
    renderRefPanel(alarmRefPanelBox, data.ref_panel || null);
  }

  function renderReports(reports) {
    if (!tableBody) return;
    tableBody.innerHTML = "";
    for (const r of reports || []) {
      const tr = document.createElement("tr");
      const cols = ["id", "created_at", "source_csv", "model_id", "feature_col"];
      for (const k of cols) {
        const td = document.createElement("td");
        td.textContent = String(r[k] ?? "");
        tr.appendChild(td);
      }
      const tdLsl = document.createElement("td");
      tdLsl.textContent = fmt(r.lsl);
      tr.appendChild(tdLsl);
      const tdUsl = document.createElement("td");
      tdUsl.textContent = fmt(r.usl);
      tr.appendChild(tdUsl);

      const tdCount = document.createElement("td");
      tdCount.textContent = `${r.n_alarm}/${r.n_total}`;
      tr.appendChild(tdCount);

      const tdAct = document.createElement("td");
      const btnView = document.createElement("button");
      btnView.type = "button";
      btnView.textContent = "查看";
      btnView.className = "secondary";
      btnView.addEventListener("click", async () => {
        try {
          await loadDetail(r.id);
          setAlarmListCollapsed(true);
          if (detailPanel && typeof detailPanel.scrollIntoView === "function") {
            detailPanel.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        } catch (e) {
          alert(`加载详情失败：${e.message}`);
        }
      });
      const btnDl = document.createElement("button");
      btnDl.type = "button";
      btnDl.textContent = "下载CSV";
      btnDl.className = "secondary";
      btnDl.addEventListener("click", () => {
        window.location.href = `/api/alarms/${r.id}/download`;
      });
      tdAct.appendChild(btnView);
      tdAct.appendChild(btnDl);
      tr.appendChild(tdAct);

      const tdRef = document.createElement("td");
      const btnRef = document.createElement("button");
      btnRef.type = "button";
      btnRef.className = "secondary";
      btnRef.textContent = r.ref_panel_available ? "查看参考点" : "参考点缺失";
      btnRef.disabled = !r.ref_panel_available;
      if (r.ref_panel_available) {
        btnRef.addEventListener("click", async () => {
          btnRef.disabled = true;
          try {
            await loadDetail(r.id);
            setAlarmListCollapsed(true);
            if (detailPanel && typeof detailPanel.scrollIntoView === "function") {
              detailPanel.scrollIntoView({ behavior: "smooth", block: "start" });
            }
          } catch (e) {
            alert(`参考点加载失败：${e.message}`);
          } finally {
            btnRef.disabled = false;
          }
        });
      }
      tdRef.appendChild(btnRef);
      tr.appendChild(tdRef);

      tableBody.appendChild(tr);
    }
    showAlarmRefPoints("");
    renderRefPanel(alarmRefPanelBox, null);
  }

  async function refresh() {
    const data = await fetchJSON("/api/alarms");
    if (specPath) specPath.textContent = data.spec_limits_path || "-";
    renderReports(data.reports || []);
  }

  await refresh();

  // Support deep-linking to a specific report detail: /alarms?report=90
  try {
    const qs = new URLSearchParams(window.location.search || "");
    const rid = Number(qs.get("report") || "");
    if (Number.isFinite(rid) && rid > 0) {
      await loadDetail(Math.floor(rid));
      setAlarmListCollapsed(true);
      if (detailPanel && typeof detailPanel.scrollIntoView === "function") {
        detailPanel.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  } catch (_) {}

  // If no ?report=, restore last opened report (best-effort)
  try {
    const qs = new URLSearchParams(window.location.search || "");
    if (!qs.get("report")) {
      const s = readAlarmsState();
      const rid = Number(s.report || "");
      if (Number.isFinite(rid) && rid > 0) {
        await loadDetail(Math.floor(rid));
      }
    }
  } catch (_) {}

  if (kindSelect) {
    kindSelect.addEventListener("change", async () => {
      if (!currentReportId) return;
      try {
        setPage(1);
        await loadEvents(1);
        writeAlarmsState({
          kind: kindSelect.value,
          base: currentBaseFilter(),
          page: currentPage(),
          report: currentReportId,
          updatedAt: Date.now(),
        });
      } catch (e) {
        alert(`加载失败：${e.message}`);
      }
    });
  }

  if (baseStatusBox) {
    baseStatusBox.addEventListener("change", async () => {
      if (!currentReportId) return;
      try {
        setPage(1);
        setBaseSummary();
        await loadEvents(1);
        writeAlarmsState({
          kind: (kindSelect && kindSelect.value) || "all",
          base: currentBaseFilter(),
          page: currentPage(),
          report: currentReportId,
          updatedAt: Date.now(),
        });
      } catch (e) {
        alert(`加载失败：${e.message}`);
      }
    });
  }

  if (btnPrevPage) {
    btnPrevPage.addEventListener("click", async () => {
      if (!currentReportId) return;
      try {
        btnPrevPage.disabled = true;
        const target = Math.max(1, currentPage() - 1);
        setPage(target);
        await loadEvents(target);
      } catch (e) {
        alert(`翻页失败：${e.message}`);
      } finally {
        setPagination();
      }
    });
  }
  if (btnNextPage) {
    btnNextPage.addEventListener("click", async () => {
      if (!currentReportId) return;
      try {
        btnNextPage.disabled = true;
        const target = currentPage() + 1;
        setPage(target);
        await loadEvents(target);
      } catch (e) {
        alert(`翻页失败：${e.message}`);
      } finally {
        setPagination();
      }
    });
  }
  if (pageInput) {
    pageInput.addEventListener("change", async () => {
      if (!currentReportId) return;
      try {
        await loadEvents(currentPage());
        writeAlarmsState({
          kind: (kindSelect && kindSelect.value) || "all",
          base: currentBaseFilter(),
          page: currentPage(),
          report: currentReportId,
          updatedAt: Date.now(),
        });
      } catch (e) {
        alert(`翻页失败：${e.message}`);
      }
    });
  }
}

main().catch((e) => alert(`初始化失败：${e.message}`));
