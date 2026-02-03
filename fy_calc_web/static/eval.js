function fmt(x) {
  if (x === null || x === undefined) return "-";
  if (typeof x === "number") {
    if (!isFinite(x)) return "-";
    return x.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  }
  return String(x);
}

function setStatus(kind, text) {
  const el = document.getElementById("evalStatus");
  if (!el) return;
  el.className = `alert ${kind || "info"}`;
  el.textContent = text || "";
  el.style.display = text ? "block" : "none";
}

function ensureLoggedIn(resp) {
  if (resp.status === 401) {
    window.location.href = "/login";
    return false;
  }
  return true;
}

const COLUMNS = [
  "model_id",
  "feature",
  "look_back",
  "horizon",
  "lsl",
  "usl",
  "rmse_step1",
  "mae_step1",
  "mean_error_step1",
  "tp_step1",
  "fp_step1",
  "fn_step1",
  "tn_step1",
  "precision_step1",
  "recall_step1",
  "f1_step1",
  "rmse_overall",
  "mae_overall",
  "mean_error_overall",
  "tp_overall",
  "fp_overall",
  "fn_overall",
  "tn_overall",
  "precision_overall",
  "recall_overall",
  "f1_overall",
  "rmse_by_step",
  "mae_by_step",
  "error",
];

function renderTable(rows) {
  const headRow = document.getElementById("evalHeadRow");
  const body = document.getElementById("evalBody");
  if (!headRow || !body) return;

  headRow.innerHTML = "";
  for (const col of COLUMNS) {
    const th = document.createElement("th");
    th.textContent = col;
    headRow.appendChild(th);
  }

  body.innerHTML = "";
  for (const r of rows || []) {
    const tr = document.createElement("tr");
    for (const col of COLUMNS) {
      const td = document.createElement("td");
      td.textContent = fmt(r[col]);
      if (col === "error" && r[col]) td.style.color = "#b91c1c";
      tr.appendChild(td);
    }
    body.appendChild(tr);
  }
}

async function runEval() {
  const meta = document.getElementById("evalMeta");
  const csvName = meta ? meta.dataset.csv : "";
  const btn = document.getElementById("btnRunEval");
  const dl = document.getElementById("btnDownloadCsv");
  if (dl && csvName) dl.href = `/api/eval/summary.csv?csv=${encodeURIComponent(csvName)}`;

  if (btn) btn.disabled = true;
  setStatus("info", "计算中…（首次可能较慢，需加载模型）");

  try {
    const resp = await fetch(`/api/eval/summary?csv=${encodeURIComponent(csvName)}`);
    if (!ensureLoggedIn(resp)) return;
    const data = await resp.json();
    if (!resp.ok) {
      setStatus("danger", data.error || `请求失败：HTTP ${resp.status}`);
      renderTable([]);
      return;
    }

    const rows = Array.isArray(data.flat_rows) ? data.flat_rows : [];
    renderTable(rows);
    setStatus("success", `完成：dataset=${data.csv} | n_rows=${data.n_rows} | generated_at=${data.generated_at}`);
  } catch (e) {
    setStatus("danger", `计算失败：${e}`);
    renderTable([]);
  } finally {
    if (btn) btn.disabled = false;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const btn = document.getElementById("btnRunEval");
  if (btn) btn.addEventListener("click", runEval);
  runEval();
});

