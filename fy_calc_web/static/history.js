async function fetchJSON(url) {
  const res = await fetch(url);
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
  if (v === null || v === undefined) return "";
  if (typeof v === "number") {
    if (!Number.isFinite(v)) return "";
    return v.toFixed(6).replace(/\.?0+$/, "");
  }
  return String(v);
}

function setupCollapsed(btn, body, storageKey) {
  if (!btn || !body) {
    return { expand: () => {}, collapse: () => {}, isCollapsed: () => false };
  }

  function setCollapsed(collapsed) {
    body.style.display = collapsed ? "none" : "";
    btn.textContent = collapsed ? "\u25b8" : "\u25be";
    btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
    try {
      localStorage.setItem(storageKey, collapsed ? "1" : "0");
    } catch (_) {}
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

  return {
    expand: () => setCollapsed(false),
    collapse: () => setCollapsed(true),
    isCollapsed: () => body.style.display === "none",
  };
}

function buildDef(run) {
  if (run.formula && run.formula.trim() !== "") {
    return run.formula;
  }
  return `${run.colA} ${run.op} ${run.colB}`;
}

function setRunsTable(runs) {
  const tbody = document.querySelector("#runsTable tbody");
  tbody.innerHTML = "";
  for (const run of runs) {
    const tr = document.createElement("tr");
    tr.dataset.runId = run.id;
    tr.innerHTML = `
      <td>${run.id}</td>
      <td>${run.created_at}</td>
      <td>${buildDef(run)}</td>
      <td>${run.stats ? run.stats.count_non_null : ""}</td>
      <td>${run.stats ? fmt(run.stats.mean) : ""}</td>
      <td>${run.stats ? fmt(run.stats.std) : ""}</td>
      <td>${run.stats && run.stats.pass_rate != null ? fmt(run.stats.pass_rate) : ""}</td>
    `;
    tbody.appendChild(tr);
  }
}

function setRunPreview(rows) {
  const tbody = document.querySelector("#runPreviewTable tbody");
  tbody.innerHTML = "";
  for (const r of rows) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${r.pvi || ""}</td><td>${fmt(r.R)}</td>`;
    tbody.appendChild(tr);
  }
}

async function loadRuns() {
  const data = await fetchJSON("/api/runs?limit=30");
  setRunsTable(data.runs || []);
}

async function loadRunDetails(runId) {
  const data = await fetchJSON(`/api/run/${runId}?previewN=500`);
  setRunPreview(data.preview || []);
}

async function main() {
  const btnRunsToggle = document.getElementById("btnRunsToggle");
  const runsSectionBody = document.getElementById("runsSectionBody");
  const btnPreviewToggle = document.getElementById("btnPreviewToggle");
  const previewSectionBody = document.getElementById("previewSectionBody");
  setupCollapsed(btnRunsToggle, runsSectionBody, "fy_history_runs_collapsed");
  const previewPanel = setupCollapsed(btnPreviewToggle, previewSectionBody, "fy_history_preview_collapsed");

  await loadRuns();
  const tbody = document.querySelector("#runsTable tbody");
  tbody.addEventListener("click", async (e) => {
    const tr = e.target.closest("tr");
    if (!tr) return;
    const runId = tr.dataset.runId;
    if (!runId) return;
    try {
      previewPanel.expand();
      await loadRunDetails(runId);
    } catch (err) {
      alert(`加载明细失败：${err.message}`);
    }
  });
}

main().catch((e) => alert(`初始化失败：${e.message}`));
