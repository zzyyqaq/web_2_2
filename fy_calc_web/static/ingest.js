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

const INGEST_STATE_KEY = "fy_ingest_state_v1";
const PENDING_TOGGLE_KEY = "fy_ingest_pending_visible";
const RECENT_TOGGLE_KEY = "fy_ingest_recent_visible";
const CONFIG_TOGGLE_KEY = "fy_ingest_config_visible";
const FEEDER_TOGGLE_KEY = "fy_ingest_feeder_visible";

function readIngestState() {
  try {
    const raw = localStorage.getItem(INGEST_STATE_KEY);
    if (!raw) return {};
    const obj = JSON.parse(raw);
    return obj && typeof obj === "object" ? obj : {};
  } catch (_) {
    return {};
  }
}

function writeIngestState(next) {
  try {
    localStorage.setItem(INGEST_STATE_KEY, JSON.stringify(next || {}));
  } catch (_) {}
}

function showBanner(type, text) {
  const el = document.getElementById("ingestBanner");
  if (!el) return;
  if (!text) {
    el.style.display = "none";
    return;
  }
  el.className = `alert ${type || "info"}`;
  el.textContent = text;
  el.style.display = "block";
}

function showRefPoints(text) {
  const el = document.getElementById("ingestRefPoints");
  if (!el) return;
  if (!text) {
    el.textContent = "";
    el.style.display = "none";
    return;
  }
  el.textContent = text;
  el.style.display = "block";
}

function updatePendingToggle(visible) {
  const btn = document.getElementById("btnPendingToggle");
  const body = document.getElementById("pendingBody");
  if (!body || !btn) return;
  const show = Boolean(visible);
  body.style.display = show ? "" : "none";
  btn.setAttribute("aria-expanded", show ? "true" : "false");
  btn.innerHTML = show ? "&#x25BE;" : "&#x25B4;";
  localStorage.setItem(PENDING_TOGGLE_KEY, show ? "true" : "false");
}

function togglePendingBody() {
  const body = document.getElementById("pendingBody");
  if (!body) return;
  const expanded = body.style.display !== "none";
  updatePendingToggle(!expanded);
}

function updateConfigToggle(visible) {
  const btn = document.getElementById("btnConfigToggle");
  const body = document.getElementById("ingestConfigBody");
  if (!body || !btn) return;
  const show = Boolean(visible);
  body.style.display = show ? "" : "none";
  btn.setAttribute("aria-expanded", show ? "true" : "false");
  btn.innerHTML = show ? "&#x25BE;" : "&#x25B4;";
  localStorage.setItem(CONFIG_TOGGLE_KEY, show ? "true" : "false");
}

function toggleConfigBody() {
  const body = document.getElementById("ingestConfigBody");
  if (!body) return;
  const expanded = body.style.display !== "none";
  updateConfigToggle(!expanded);
}

function updateFeederToggle(visible) {
  const btn = document.getElementById("btnFeederToggle");
  const body = document.getElementById("feederBody");
  if (!body || !btn) return;
  const show = Boolean(visible);
  body.style.display = show ? "" : "none";
  btn.setAttribute("aria-expanded", show ? "true" : "false");
  btn.innerHTML = show ? "&#x25BE;" : "&#x25B4;";
  localStorage.setItem(FEEDER_TOGGLE_KEY, show ? "true" : "false");
}

function toggleFeederBody() {
  const body = document.getElementById("feederBody");
  if (!body) return;
  const expanded = body.style.display !== "none";
  updateFeederToggle(!expanded);
}

function updateRecentToggle(visible) {
  const btn = document.getElementById("btnRecentToggle");
  const body = document.getElementById("recentBody");
  if (!body || !btn) return;
  const show = Boolean(visible);
  body.style.display = show ? "" : "none";
  btn.setAttribute("aria-expanded", show ? "true" : "false");
  btn.innerHTML = show ? "&#x25BE;" : "&#x25B4;";
  localStorage.setItem(RECENT_TOGGLE_KEY, show ? "true" : "false");
}

function toggleRecentBody() {
  const body = document.getElementById("recentBody");
  if (!body) return;
  const expanded = body.style.display !== "none";
  updateRecentToggle(!expanded);
}

function formatRefPoints(refPoints) {
  if (!refPoints) return "";
  if (Array.isArray(refPoints)) {
    const pts = refPoints.map((x) => String(x || "").trim()).filter(Boolean);
    return pts.length ? `参考点(列名)：${pts.join(", ")}` : "";
  }
  if (typeof refPoints === "object") {
    const keys = Object.keys(refPoints).sort();
    const parts = [];
    for (const k of keys) {
      const v = refPoints[k];
      const pts = Array.isArray(v) ? v.map((x) => String(x || "").trim()).filter(Boolean) : [];
      if (pts.length) parts.push(`${k} <- ${pts.join(", ")}`);
    }
    return parts.length ? `参考点(列名)：${parts.join("; ")}` : "";
  }
  return "";
}

function fmt(v) {
  if (v === null || v === undefined) return "";
  if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(6).replace(/\.?0+$/, "") : "NaN";
  return String(v);
}

function fmtBool(v) {
  if (v === true) return "true";
  if (v === false) return "false";
  return "";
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
  const asOfParts = [
    asOf.pvi ? `PVI=${String(asOf.pvi)}` : null,
    asOf.timestamp ? `t=${String(asOf.timestamp)}` : null,
  ].filter(Boolean);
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
      el.appendChild(details);
    }
  }
}

async function previewOne(name) {
  const data = await fetchJSON(`/api/ingest/preview?name=${encodeURIComponent(name)}&lines=120`);
  const dlg = document.getElementById("previewDialog");
  const meta = document.getElementById("previewMeta");
  const pre = document.getElementById("previewText");

  if (meta) {
    const parts = [
      `name=${data.name || name}`,
      data.size != null ? `size=${data.size}` : null,
      data.mtime ? `mtime=${data.mtime}` : null,
      data.stable != null ? `stable=${data.stable}` : null,
    ].filter(Boolean);
    const s = data.summary || {};
    if (s && s.can_parse === false && s.parse_error) parts.push(`parse_error=${s.parse_error}`);
    meta.textContent = parts.join(" | ");
  }
  if (pre) pre.textContent = data.preview || "";

  if (dlg && typeof dlg.showModal === "function") dlg.showModal();
}

function renderPending(files) {
  const tbody = document.querySelector("#pendingTable tbody");
  tbody.innerHTML = "";
  for (const f of files || []) {
    const tr = document.createElement("tr");
    const tds = [
      f.name,
      fmt(f.size),
      f.mtime || "",
      fmtBool(f.stable),
    ];
    for (const x of tds) {
      const td = document.createElement("td");
      td.textContent = x;
      tr.appendChild(td);
    }

    const tdAct = document.createElement("td");
    tdAct.style.display = "flex";
    tdAct.style.gap = "6px";

    const btnPrev = document.createElement("button");
    btnPrev.className = "secondary";
    btnPrev.textContent = "预览";
    btnPrev.onclick = async () => {
      btnPrev.disabled = true;
      showBanner("info", `预览：${f.name}`);
      try {
        await previewOne(f.name);
        showBanner(null, "");
      } catch (e) {
        showBanner("error", `预览失败：${e.message}`);
      } finally {
        btnPrev.disabled = false;
      }
    };
    tdAct.appendChild(btnPrev);

    const btn = document.createElement("button");
    btn.className = "secondary";
    btn.textContent = "完整处理";
    btn.disabled = f.stable === false;
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await processOne(f.name);
      } finally {
        btn.disabled = false;
      }
    };
    tdAct.appendChild(btn);

    const btnDel = document.createElement("button");
    btnDel.className = "secondary";
    btnDel.textContent = "完整处理并删除";
    btnDel.disabled = f.stable === false;
    btnDel.onclick = async () => {
      btnDel.disabled = true;
      try {
        await processOne(f.name, true);
      } finally {
        btnDel.disabled = false;
      }
    };
    tdAct.appendChild(btnDel);

    tr.appendChild(tdAct);
    tbody.appendChild(tr);
  }
}

function renderRecent(rows) {
  const tbody = document.querySelector("#recentTable tbody");
  tbody.innerHTML = "";

  function renderPredCell(td, reportId, nAlarm) {
    const id = reportId == null ? null : Number(reportId);
    if (!id || !Number.isFinite(id)) {
      td.textContent = "";
      return;
    }
    const a = document.createElement("a");
    a.href = `/api/alarms/${id}/download`;
    a.textContent = `#${id}`;
    a.title = "下载预警报告 CSV";
    td.appendChild(a);
    const n = nAlarm == null ? null : Number(nAlarm);
    if (n != null && Number.isFinite(n)) {
      const span = document.createElement("span");
      span.textContent = ` (n=${n})`;
      td.appendChild(span);
    }
  }

  for (const r of rows || []) {
    const tr = document.createElement("tr");
    const fixed = [
      r.processed_at || "",
      r.file_name || "",
      fmt(r.n_rows),
      r.last_ts || "",
    ];
    for (const c of fixed) {
      const td = document.createElement("td");
      td.textContent = c;
      tr.appendChild(td);
    }

    const tdStatus = document.createElement("td");
    tdStatus.textContent = r.status || "";
    const st = String(r.status || "").toLowerCase();
    if (st.includes("error")) tdStatus.style.color = "#ef4444";
    else if (st.includes("warn")) tdStatus.style.color = "#f59e0b";
    else if (st.includes("oos") || st.includes("pred_alarm")) tdStatus.style.color = "#ef4444";
    tr.appendChild(tdStatus);
    const tdRef = document.createElement("td");
    const btnRef = document.createElement("button");
    btnRef.className = "secondary";
    btnRef.textContent = r.ref_panel_available ? "查看参考点" : "参考点缺失";
    btnRef.disabled = !r.ref_panel_available;
    btnRef.style.minWidth = "120px";
    if (r.ref_panel_available) {
      btnRef.addEventListener("click", async () => {
        const panelEl = document.getElementById("ingestRefPanel");
        btnRef.disabled = true;
        try {
          const data = await fetchJSON(`/api/ingest/ref-panel?id=${encodeURIComponent(r.record_id)}`);
          showRefPoints(formatRefPoints(data.ref_points || {}));
          renderRefPanel(panelEl, data.ref_panel || null);
          showBanner("info", `参考点：${data.file_name || r.file_name || ""}`);
        } catch (e) {
          showBanner("error", `读取参考点失败：${e.message || e}`);
        } finally {
          btnRef.disabled = false;
        }
      });
    }
    tdRef.appendChild(btnRef);
    tr.appendChild(tdRef);
    const tdMsg = document.createElement("td");
    tdMsg.textContent = r.message || "";
    tr.appendChild(tdMsg);

    tbody.appendChild(tr);
  }
}

async function refreshStatus() {
  const data = await fetchJSON("/api/ingest/status");
  const root = document.getElementById("ingestConfig");
  const pause = data.autorun_paused ? "paused" : "active";
  const autorun = data.autorun
    ? `autorun=on(${data.autorun_thread_alive ? "running" : "stopped"}, ${pause})`
    : "autorun=off";
  root.textContent =
    `incoming=${data.incoming_dir} | pattern=${data.pattern} | stableSeconds=${data.stable_seconds}` +
    ` | deleteOnSuccess=${data.delete_on_success} | runModels=${data.run_models} | dedup=${data.dedup} | rollingDefault=${data.rolling_default}` +
    ` | ${autorun} | pollSeconds=${data.poll_seconds} | maxPerCycle=${data.max_per_cycle}`;

  const chkPause = document.getElementById("chkAutorunPause");
  if (chkPause) chkPause.checked = data.autorun_paused === true;
}

async function scan() {
  const data = await fetchJSON("/api/ingest/scan", { method: "POST" });
  renderPending(data.files || []);
  renderRecent(data.recent || []);
}

function renderFeederStatus(data) {
  const el = document.getElementById("feederStatus");
  const sel = document.getElementById("feederSource");
  const btnStart = document.getElementById("btnFeederStart");
  const btnStop = document.getElementById("btnFeederStop");
  const btnUpload = document.getElementById("btnFeederUpload");

  if (!el) return;
  if (!data || data.enabled !== true) {
    el.textContent = "Feeder 未启用（FY_FEEDER_ENABLED=0）";
    if (btnStart) btnStart.disabled = true;
    if (btnStop) btnStop.disabled = true;
    if (btnUpload) btnUpload.disabled = true;
    if (sel) sel.disabled = true;
    return;
  }

  const state = data.state || {};
  const sources = Array.isArray(data.sources) ? data.sources : [];

  if (sel) {
    const current = sel.value;
    sel.innerHTML = "";
    const opt0 = document.createElement("option");
    opt0.value = "";
    opt0.textContent = sources.length ? "请选择样例…" : "（请先上传样例 TXT）";
    sel.appendChild(opt0);
    for (const s of sources) {
      const opt = document.createElement("option");
      opt.value = s.name || "";
      opt.textContent = s.name || "";
      sel.appendChild(opt);
    }
    if (current && sources.some((x) => x.name === current)) sel.value = current;
  }

  const running = state.running === true;
  if (btnStart) btnStart.disabled = running || !(sel && sel.value);
  if (btnStop) btnStop.disabled = !running;

  const parts = [
    `enabled=true`,
    `running=${running}`,
    data.incoming_dir ? `incoming=${data.incoming_dir}` : null,
    data.source_dir ? `sourceDir=${data.source_dir}` : null,
    state.source ? `source=${state.source}` : null,
    state.interval_seconds != null ? `interval=${state.interval_seconds}s` : null,
    state.batch != null ? `batch=${state.batch}` : null,
    state.dropped != null ? `dropped=${state.dropped}` : null,
    state.last_drop ? `lastDrop=${state.last_drop}` : null,
    state.last_error ? `lastError=${state.last_error}` : null,
  ].filter(Boolean);
  el.textContent = parts.join(" | ");
}

async function refreshFeeder() {
  const data = await fetchJSON("/api/ingest/feeder/status");
  renderFeederStatus(data);
  return data;
}

async function feederUploadSample() {
  const fileInput = document.getElementById("feederUploadFile");
  const f = fileInput?.files?.[0];
  if (!f) {
    showBanner("warn", "请选择一个 .txt 样例文件再上传");
    return;
  }
  const fd = new FormData();
  fd.append("file", f);
  const res = await fetch("/api/ingest/feeder/upload", { method: "POST", body: fd });
  if (res.status === 401) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
    return;
  }
  if (!res.ok) {
    throw new Error((await res.text()) || `HTTP ${res.status}`);
  }
  const data = await res.json();
  if (!data.uploaded) throw new Error(data.error || "upload failed");
  showBanner("success", `上传成功：${data.name}`);
  await refreshFeeder();
}

async function feederStart() {
  const sel = document.getElementById("feederSource");
  const interval = document.getElementById("feederInterval");
  const batch = document.getElementById("feederBatch");

  const source = String(sel?.value || "").trim();
  if (!source) {
    showBanner("warn", "请选择样例文件");
    return;
  }
  const intervalSeconds = Math.max(1, Math.min(3600, Number(interval?.value || 100)));
  const b = Math.max(1, Math.min(50, Number(batch?.value || 1)));

  const data = await fetchJSON("/api/ingest/feeder/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source, intervalSeconds, batch: b }),
  });
  if (data && data.started) {
    showBanner("success", `开始模拟投放：${source} | interval=${intervalSeconds}s | batch=${b}`);
  } else {
    showBanner("error", `启动失败：${data?.error || "unknown"}`);
  }
  await refreshFeeder();
}

async function feederStop() {
  await fetchJSON("/api/ingest/feeder/stop", { method: "POST" });
  showBanner("info", "已停止模拟投放");
  await refreshFeeder();
}

function bannerForProcessResult(data) {
  if (!data) return;
  showRefPoints(formatRefPoints(data.ref_points));
  renderRefPanel(document.getElementById("ingestRefPanel"), data.ref_panel || null);
  if (data.processed === false) {
    showBanner("warn", `未处理：${data.error || "unknown"}`);
    return;
  }
  const status = String(data.status || "").toLowerCase();
  const msg = data.message ? ` | ${data.message}` : "";
  if (status.includes("error")) showBanner("error", `处理失败：${data.file || ""} | ${data.message || ""}`);
  else if (status.includes("warn")) showBanner("warn", `处理完成（有告警/警告）：${data.file || ""}${msg}`);
  else if (status.includes("oos") || status.includes("pred_alarm")) showBanner("error", `触发预警：${data.file || ""}${msg}`);
  else if (status.includes("dup")) showBanner("info", `重复文件（已去重）：${data.file || ""}${msg}`);
  else showBanner("success", `处理完成：${data.file || ""}${msg}`);
}

async function processOne(name, deleteAfter) {
  const data = await fetchJSON("/api/ingest/process", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, delete: !!deleteAfter, runModels: true }),
  });
  bannerForProcessResult(data);
  if (data && data.processed) {
    await scan();
  }
}

async function processNext() {
  const data = await fetchJSON("/api/ingest/process", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: "", delete: true, runModels: true }),
  });
  bannerForProcessResult(data);
  if (data && data.processed) {
    await scan();
  }
}

async function main() {
  const btnScan = document.getElementById("btnScan");
  const btnProcessNext = document.getElementById("btnProcessNext");
  const chkAutorunPause = document.getElementById("chkAutorunPause");
  const chkAutoRefresh = document.getElementById("chkAutoRefresh");
  const autoRefreshSeconds = document.getElementById("autoRefreshSeconds");
  const btnFeederRefresh = document.getElementById("btnFeederRefresh");
  const btnFeederStart = document.getElementById("btnFeederStart");
  const btnFeederStop = document.getElementById("btnFeederStop");
  const btnFeederUpload = document.getElementById("btnFeederUpload");
  const feederSource = document.getElementById("feederSource");
  const feederInterval = document.getElementById("feederInterval");
  const feederBatch = document.getElementById("feederBatch");
  let timer = null;

  const ingestConfigBody = document.getElementById("ingestConfigBody");
  const btnConfigToggle = document.getElementById("btnConfigToggle");
  if (btnConfigToggle && ingestConfigBody) {
    const stored = localStorage.getItem(CONFIG_TOGGLE_KEY);
    const show = stored !== "false";
    updateConfigToggle(show);
    btnConfigToggle.addEventListener("click", toggleConfigBody);
  }
  const feederBody = document.getElementById("feederBody");
  const btnFeederToggle = document.getElementById("btnFeederToggle");
  if (btnFeederToggle && feederBody) {
    const stored = localStorage.getItem(FEEDER_TOGGLE_KEY);
    const show = stored !== "false";
    updateFeederToggle(show);
    btnFeederToggle.addEventListener("click", toggleFeederBody);
  }

  const pendingBody = document.getElementById("pendingBody");
  const btnPendingToggle = document.getElementById("btnPendingToggle");
  if (btnPendingToggle && pendingBody) {
    const stored = localStorage.getItem(PENDING_TOGGLE_KEY);
    const show = stored !== "false";
    updatePendingToggle(show);
    btnPendingToggle.addEventListener("click", togglePendingBody);
  }
  const recentBody = document.getElementById("recentBody");
  const btnRecentToggle = document.getElementById("btnRecentToggle");
  if (btnRecentToggle && recentBody) {
    const stored = localStorage.getItem(RECENT_TOGGLE_KEY);
    const show = stored !== "false";
    updateRecentToggle(show);
    btnRecentToggle.addEventListener("click", toggleRecentBody);
  }

  // restore user UI preferences
  try {
    const s = readIngestState();
    if (autoRefreshSeconds && s.autoRefreshSeconds != null) {
      const v = Number(s.autoRefreshSeconds);
      if (Number.isFinite(v) && v > 0) autoRefreshSeconds.value = String(Math.floor(v));
    }
    if (chkAutoRefresh && s.autoRefresh === true) chkAutoRefresh.checked = true;
  } catch (_) {}

  // restore feeder UI prefs (must be before refreshFeeder so selection can be applied)
  try {
    const d = readIngestState();
    if (feederInterval && d.feederInterval != null) feederInterval.value = String(d.feederInterval);
    if (feederBatch && d.feederBatch != null) feederBatch.value = String(d.feederBatch);
    if (feederSource && d.feederSource) feederSource.value = String(d.feederSource);
  } catch (_) {}

  await refreshStatus();
  await refreshFeeder().catch(() => {});
  await scan().catch(() => {});

  if (chkAutorunPause) {
    chkAutorunPause.addEventListener("change", async () => {
      chkAutorunPause.disabled = true;
      try {
        await fetchJSON("/api/ingest/autorun/pause", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ paused: chkAutorunPause.checked === true }),
        });
        await refreshStatus();
      } catch (e) {
        alert(`设置失败：${e.message}`);
      } finally {
        chkAutorunPause.disabled = false;
      }
    });
  }

  btnScan.addEventListener("click", async () => {
    btnScan.disabled = true;
    try {
      showBanner(null, "");
      await scan();
    } finally {
      btnScan.disabled = false;
    }
  });

  btnProcessNext.addEventListener("click", async () => {
    btnProcessNext.disabled = true;
    try {
      await processNext();
    } finally {
      btnProcessNext.disabled = false;
    }
  });

  function stopAuto() {
    if (timer) clearInterval(timer);
    timer = null;
  }

  function startAuto() {
    stopAuto();
    const sec = Math.max(1, Math.min(600, Number(autoRefreshSeconds?.value || 5)));
    timer = setInterval(() => {
      scan().catch((e) => showBanner("error", `自动刷新失败：${e.message}`));
    }, sec * 1000);
    writeIngestState({ autoRefresh: true, autoRefreshSeconds: sec, updatedAt: Date.now() });
  }

  chkAutoRefresh?.addEventListener("change", () => {
    if (chkAutoRefresh.checked) startAuto();
    else {
      stopAuto();
      writeIngestState({
        autoRefresh: false,
        autoRefreshSeconds: Number(autoRefreshSeconds?.value || 5),
        updatedAt: Date.now(),
      });
    }
  });

  autoRefreshSeconds?.addEventListener("change", () => {
    if (chkAutoRefresh?.checked) startAuto();
    else {
      writeIngestState({
        autoRefresh: !!chkAutoRefresh?.checked,
        autoRefreshSeconds: Number(autoRefreshSeconds?.value || 5),
        updatedAt: Date.now(),
      });
    }
  });

  if (chkAutoRefresh?.checked) startAuto();

  btnFeederRefresh?.addEventListener("click", async () => {
    btnFeederRefresh.disabled = true;
    try {
      await refreshFeeder();
    } finally {
      btnFeederRefresh.disabled = false;
    }
  });

  btnFeederUpload?.addEventListener("click", async () => {
    btnFeederUpload.disabled = true;
    try {
      await feederUploadSample();
    } catch (e) {
      showBanner("error", `上传失败：${e.message}`);
    } finally {
      btnFeederUpload.disabled = false;
    }
  });

  btnFeederStart?.addEventListener("click", async () => {
    btnFeederStart.disabled = true;
    try {
      await feederStart();
    } catch (e) {
      showBanner("error", `启动失败：${e.message}`);
    } finally {
      btnFeederStart.disabled = false;
    }
  });

  btnFeederStop?.addEventListener("click", async () => {
    btnFeederStop.disabled = true;
    try {
      await feederStop();
    } catch (e) {
      showBanner("error", `停止失败：${e.message}`);
    } finally {
      btnFeederStop.disabled = false;
    }
  });

  feederSource?.addEventListener("change", () => {
    const d = readIngestState();
    writeIngestState({ ...d, feederSource: feederSource.value, updatedAt: Date.now() });
    refreshFeeder().catch(() => {});
  });

  feederInterval?.addEventListener("change", () => {
    const d = readIngestState();
    writeIngestState({ ...d, feederInterval: Number(feederInterval.value || 100), updatedAt: Date.now() });
  });

  feederBatch?.addEventListener("change", () => {
    const d = readIngestState();
    writeIngestState({ ...d, feederBatch: Number(feederBatch.value || 1), updatedAt: Date.now() });
  });
}

main().catch((e) => alert(`初始化失败：${e.message}`));
